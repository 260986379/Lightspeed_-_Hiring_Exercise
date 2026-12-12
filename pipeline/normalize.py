"""Normalize: turn raw unified records into clean, comparable values + flags.

Principles
- Deterministic only. Every rule here is a regex, a format list or a lookup;
  no LLM touches identifiers, dates or scores.
- Flag, never delete. Duplicates, noise and unparseable values stay in the
  dataset with a flag and a reason, so every exclusion is auditable and
  reversible. `include_in_ai` is the single switch later steps use.
- Raw values are kept next to clean ones (`*_raw`) for before/after evidence.
- Per-source facts (date formats, score scales) come from config/sources.yaml;
  logic shared by every source lives here.

Run on its own:  python -m pipeline.normalize
"""
from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yaml

from pipeline.ingest import CONFIG_PATH, OUTPUT_PATH as RAW_UNIFIED_PATH, ROOT, attribute_column
from pipeline.profiling import detect_languages

OUTPUT_PATH = ROOT / "data" / "interim" / "normalized.csv"

log = logging.getLogger(__name__)


# ------------------------------------------------------------- merchant ids
# Observed variants: 40226, 040585, ls_040116, LS-40566, ls-40547, LS_040389,
# M-40356, 40510-POS, plus stray whitespace. All encode the same number.
# Assumption (documented): LS / M / -POS are cosmetic prefixes/suffixes of one
# id system. Supported by profiling: every variant falls in the same numeric
# range and the union of merchants is unchanged by including them.
MERCHANT_ID_PATTERN = re.compile(r"^(?:LS|M)?[-_]?0*(\d+)(?:-POS)?$", re.IGNORECASE)
CANONICAL_MERCHANT_PREFIX = "LS-"


def normalize_merchant_id(raw) -> tuple[str | None, str]:
    """-> (canonical id or None, status: ok | missing | unparseable)."""
    if raw is None or pd.isna(raw) or str(raw).strip() == "":
        return None, "missing"
    match = MERCHANT_ID_PATTERN.match(str(raw).strip())
    if not match:
        return None, "unparseable"  # kept raw; surfaced by validate.py
    return f"{CANONICAL_MERCHANT_PREFIX}{match.group(1)}", "ok"


# ---------------------------------------------------------------- timestamps
def parse_timestamp(raw, formats: list[str], naive_tz: str) -> tuple[pd.Timestamp, str]:
    """Try each configured format in order. -> (UTC timestamp or NaT, status).

    status: ok | assumed_tz (time without offset, naive_tz applied)
            | date_only (no time of day) | unparseable
    Explicit formats instead of a permissive parser: an unexpected format is
    flagged rather than silently guessed (e.g. 10/08 read as 10 Aug).
    """
    if raw is None or pd.isna(raw):
        return pd.NaT, "unparseable"
    s = str(raw).strip()
    for fmt in formats:
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        if dt.tzinfo is None:
            status = "assumed_tz" if "%H" in fmt else "date_only"
            return pd.Timestamp(dt.replace(tzinfo=ZoneInfo(naive_tz))).tz_convert("UTC"), status
        return pd.Timestamp(dt).tz_convert("UTC"), "ok"
    return pd.NaT, "unparseable"


# --------------------------------------------------------------------- text
def clean_text(raw) -> str | None:
    """Unicode-normalize, collapse whitespace. Content is never rewritten."""
    if raw is None or pd.isna(raw):
        return None
    text = unicodedata.normalize("NFC", str(raw))
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def match_key(text: str | None) -> str | None:
    """Lowercased, punctuation-light form used only for matching/dedup."""
    if not isinstance(text, str) or not text:
        return None
    return re.sub(r"[^\w]+", " ", text.lower()).strip()


# Zero-signal messages: auto-replies and "thanks, close it" confirmations.
# Shared across sources because auto-replies can arrive through any channel.
# Found in profiling (shortest texts) and cross-checked in validate.py against
# the support system's own "closed automated reply" resolution label.
NOISE_PATTERNS: dict[str, re.Pattern] = {
    "auto_reply": re.compile(
        r"^\s*\[?(auto(matic|mated)?[- ]?(reply|response))\]?|out of (the )?office", re.IGNORECASE),
    "closing_confirmation": re.compile(
        r"(you can )?close (this|the) ticket|all set on our end|disregard my (earlier|previous) message",
        re.IGNORECASE),
}


def noise_reason(text: str | None) -> str | None:
    if not isinstance(text, str) or not text:
        return None
    for reason, pattern in NOISE_PATTERNS.items():
        if pattern.search(text):
            return reason
    return None


# Guard for future exports: U+FFFD means bytes were lost before the data reached
# us (not recoverable). None in the current data; a suspected case during
# profiling was an em dash mis-rendered by the terminal (data_quality.md §7).
ENCODING_ERROR_CHARS = "�"


# ------------------------------------------------------- platform & versions
PLATFORM_LABELS = {"ios": "iOS", "android": "Android", "web": "Web"}
# Android builds carry an "-a" suffix (6.4.1-a = Android build of 6.4.1);
# the base version makes iOS/Android comparable.
ANDROID_BUILD_SUFFIX = re.compile(r"-a$", re.IGNORECASE)


def normalize_platform(raw) -> str | None:
    if raw is None or pd.isna(raw):
        return None
    key = str(raw).strip().lower()
    return PLATFORM_LABELS.get(key, str(raw).strip())


def version_base(raw) -> str | None:
    if raw is None or pd.isna(raw):
        return None
    return ANDROID_BUILD_SUFFIX.sub("", str(raw).strip())


# -------------------------------------------------------------------- scores
def bucket_score(value: float, score_type: str) -> str | None:
    """Comparable sentiment bucket per scale type.

    nps: standard NPS bands (0-6 detractor, 7-8 passive, 9-10 promoter).
    csat / rating (1-5): 1-2 negative, 3 neutral, 4-5 positive.
    """
    if pd.isna(value):
        return None
    if score_type == "nps":
        return "negative" if value <= 6 else "neutral" if value <= 8 else "positive"
    if score_type in {"csat", "rating"}:
        return "negative" if value <= 2 else "neutral" if value == 3 else "positive"
    return None


def resolve_scale(spec: dict, row: pd.Series) -> dict | None:
    """Pick the score scale for a row: fixed per source, or chosen by a field."""
    scale = spec.get("score_scale")
    if not scale:
        return None
    if "by" not in scale:
        return scale
    selector = row.get(attribute_column(spec["name"], scale["by"]))
    if selector is None or pd.isna(selector):
        return None
    return scale["scales"].get(str(selector).strip().lower())


def normalize_score(raw, scale: dict | None) -> dict:
    out = {"score_type": None, "score_value": float("nan"), "score_norm": float("nan"),
           "score_bucket": None, "score_status": "none"}
    if raw is None or pd.isna(raw):
        return out
    if scale is None:
        out["score_status"] = "unknown_scale"
        return out
    out["score_type"] = scale["type"]
    value = pd.to_numeric(str(raw).strip(), errors="coerce")
    if pd.isna(value):
        out["score_status"] = "unparseable"
        return out
    if not scale["min"] <= value <= scale["max"]:
        out["score_status"] = "out_of_range"
        return out
    out.update(score_value=float(value),
               score_norm=round((value - scale["min"]) / (scale["max"] - scale["min"]), 3),
               score_bucket=bucket_score(value, scale["type"]),
               score_status="ok")
    return out


# --------------------------------------------------------------- duplicates
def flag_duplicates(df: pd.DataFrame, window_seconds: int) -> pd.DataFrame:
    """Same source + merchant + score type + text within `window_seconds` of the
    previous copy = double submission. The earliest copy is kept as the original.

    - Records without a merchant id are never deduplicated: identical text from
      unknown merchants can't be told apart from genuinely separate feedback
      (texts repeat heavily across merchants, see profiling).
    - Score type is part of the key: the same comment on an NPS and a CSAT
      survey is two answers to two instruments, not a duplicate.
    - For date-only sources the window effectively means "same day".
    - The window is measured from the previous copy, so a chain of copies each
      within the window is one duplicate group even if it spans longer.
    """
    df["is_duplicate"] = False
    df["duplicate_of"] = pd.Series(pd.NA, index=df.index, dtype="string")
    eligible = df[df["merchant_id"].notna() & df["text_key"].notna() & df["timestamp_utc"].notna()]
    keys = ["source", "merchant_id", "score_type", "text_key"]
    # stable sort + record_key tie-break: date-only copies share a timestamp, so
    # without it the "original" would be picked arbitrarily
    ordered = eligible.sort_values(["timestamp_utc", "record_key"], kind="stable")
    for _, group in ordered.groupby(keys, dropna=False, sort=False):
        if len(group) < 2:
            continue
        original_key, last_ts = group["record_key"].iloc[0], group["timestamp_utc"].iloc[0]
        for idx, ts in zip(group.index[1:], group["timestamp_utc"].iloc[1:]):
            if (ts - last_ts).total_seconds() <= window_seconds:
                df.at[idx, "is_duplicate"] = True
                df.at[idx, "duplicate_of"] = original_key
            else:
                original_key = df.at[idx, "record_key"]
            last_ts = ts
    return df


# ---------------------------------------------------------------------- main
def load_settings(path: Path = CONFIG_PATH) -> tuple[dict, dict[str, dict]]:
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    specs = {s["name"]: s for s in config["sources"]}
    for name, spec in specs.items():
        scale = spec.get("score_scale") or {}
        # a per-row scale selector must be carried through ingest as an attribute,
        # otherwise every score would silently become "unknown_scale"
        if "by" in scale and scale["by"] not in (spec.get("attributes") or []):
            raise ValueError(f"{name}: score_scale.by '{scale['by']}' must also be listed under attributes")
    return config.get("defaults", {}) or {}, specs


def normalize(raw: pd.DataFrame, config_path: Path = CONFIG_PATH,
              output_path: Path | None = OUTPUT_PATH) -> pd.DataFrame:
    defaults, specs = load_settings(config_path)
    naive_tz = defaults.get("naive_timezone", "UTC")
    window = int(defaults.get("dedup_window_seconds", 300))

    df = raw.copy()
    unknown = set(df["source"]) - set(specs)
    if unknown:
        raise ValueError(f"Records from source(s) not in config: {sorted(unknown)}")

    # keep raw values for before/after evidence
    for col in ["merchant_id", "timestamp", "text", "score", "platform", "app_version"]:
        df[f"{col}_raw"] = df[col]

    ids = df["merchant_id_raw"].map(normalize_merchant_id)
    df["merchant_id"] = ids.str[0]
    df["merchant_id_status"] = ids.str[1]

    parsed = [parse_timestamp(r, specs[s].get("timestamp_formats", []), naive_tz)
              for r, s in zip(df["timestamp_raw"], df["source"])]
    df["timestamp_utc"] = pd.to_datetime([p[0] for p in parsed], utc=True)
    df["timestamp_status"] = [p[1] for p in parsed]
    df["date"] = df["timestamp_utc"].dt.date

    df["text"] = df["text_raw"].map(clean_text)
    df["text_key"] = df["text"].map(match_key)
    df["has_text"] = df["text"].notna()
    df["has_encoding_error"] = df["text"].fillna("").str.contains(ENCODING_ERROR_CHARS, regex=False)
    df["language"] = detect_languages(df["text"])

    df["platform"] = df["platform_raw"].map(normalize_platform)
    df["app_version"] = df["app_version_raw"].map(lambda v: None if pd.isna(v) else str(v).strip())
    df["app_version_base"] = df["app_version"].map(version_base)

    scores = pd.DataFrame(
        [normalize_score(row["score_raw"], resolve_scale(specs[row["source"]], row)) for _, row in df.iterrows()],
        index=df.index)
    # raw values live on in *_raw; drop originals that have no cleaned replacement
    df = df.drop(columns=["score", "timestamp"]).join(scores)

    df["noise_reason"] = df["text"].map(noise_reason)
    df["is_noise"] = df["noise_reason"].notna()
    df = flag_duplicates(df, window)

    df["include_in_ai"] = df["has_text"] & ~df["is_duplicate"] & ~df["is_noise"]
    df["exclusion_reason"] = None
    df.loc[~df["has_text"], "exclusion_reason"] = "no_text"
    df.loc[df["is_noise"], "exclusion_reason"] = "noise:" + df["noise_reason"].astype(str)
    df.loc[df["is_duplicate"], "exclusion_reason"] = "duplicate"

    _log_summary(df)
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(output_path, index=False)
        log.info("wrote %s", output_path.relative_to(ROOT))
    return df


BOOL_COLUMNS = ["has_text", "has_encoding_error", "is_noise", "is_duplicate", "include_in_ai"]
FLOAT_COLUMNS = ["score_value", "score_norm"]


def read_normalized(path: Path = OUTPUT_PATH) -> pd.DataFrame:
    """Load normalized.csv with the types restored (CSV stores everything as text)."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""])
    for col in BOOL_COLUMNS:
        df[col] = df[col].map({"True": True, "False": False}).astype(bool)
    for col in FLOAT_COLUMNS:
        df[col] = pd.to_numeric(df[col])
    df["source_row"] = pd.to_numeric(df["source_row"]).astype(int)
    df["timestamp_utc"] = pd.to_datetime(df["timestamp_utc"], utc=True)
    df["date"] = df["timestamp_utc"].dt.date
    return df


def _log_summary(df: pd.DataFrame) -> None:
    summary = df.groupby("source").agg(
        rows=("record_key", "size"),
        merchant_ok=("merchant_id_status", lambda s: (s == "ok").sum()),
        merchant_missing=("merchant_id_status", lambda s: (s == "missing").sum()),
        merchant_unparseable=("merchant_id_status", lambda s: (s == "unparseable").sum()),
        ts_assumed_tz=("timestamp_status", lambda s: (s == "assumed_tz").sum()),
        ts_date_only=("timestamp_status", lambda s: (s == "date_only").sum()),
        ts_unparseable=("timestamp_status", lambda s: (s == "unparseable").sum()),
        no_text=("has_text", lambda s: (~s).sum()),
        encoding_errors=("has_encoding_error", "sum"),
        noise=("is_noise", "sum"),
        duplicates=("is_duplicate", "sum"),
        bad_scores=("score_status", lambda s: s.isin(["unparseable", "out_of_range", "unknown_scale"]).sum()),
        include_in_ai=("include_in_ai", "sum"),
    )
    log.info("normalization summary:\n%s", summary.to_string())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raw = pd.read_csv(RAW_UNIFIED_PATH, dtype=str, keep_default_na=False, na_values=[""])
    normalize(raw)
