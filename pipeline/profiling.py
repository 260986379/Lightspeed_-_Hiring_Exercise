"""Generic, assumption-free data profiling.

Nothing here knows about specific sources or expected problems: every check runs
the same way on any DataFrame. That keeps exploration honest (anomalies surface
from the data, not from what we expected to find) and lets us re-run the exact
same profile on the cleaned dataset to confirm fixes.
"""
from __future__ import annotations

import re

import pandas as pd

# Columns whose average length exceeds this are treated as free text.
TEXT_MIN_AVG_LEN = 40


# ---------------------------------------------------------------- value shapes
def value_shape(value) -> str:
    """Reduce a value to its format: letters -> A/a, digits -> 9, rest kept.

    'LS-40481' -> 'AA-99999', 'ls_040116' -> 'aa_999999'.
    Leading/trailing whitespace is made visible as '␣' because it silently
    breaks joins.
    """
    if value is None or value is pd.NA or (isinstance(value, float) and pd.isna(value)):
        return "<null>"
    s = str(value)
    if s == "":
        return "<empty>"
    core = s.strip()
    shape = re.sub(r"[A-Z]", "A", core)
    shape = re.sub(r"[a-z]", "a", shape)
    shape = re.sub(r"[0-9]", "9", shape)
    lead = "␣" if s[:1].isspace() else ""
    trail = "␣" if s[-1:].isspace() else ""
    return f"{lead}{shape}{trail}"


def shape_profile(series: pd.Series, examples: int = 3) -> pd.DataFrame:
    """Count each distinct format in a column, with example raw values."""
    shapes = series.map(value_shape)
    out = (
        pd.DataFrame({"shape": shapes, "value": series})
        .groupby("shape", dropna=False)
        .agg(count=("value", "size"),
             examples=("value", lambda v: list(v.dropna().astype(str).unique()[:examples])))
        .sort_values("count", ascending=False)
    )
    out["pct"] = (out["count"] / len(series) * 100).round(1)
    return out[["count", "pct", "examples"]]


# ------------------------------------------------------------- column overview
def is_text_column(series: pd.Series) -> bool:
    s = series.dropna().astype(str)
    return len(s) > 0 and s.str.len().mean() > TEXT_MIN_AVG_LEN


def column_overview(df: pd.DataFrame, top: int = 5) -> pd.DataFrame:
    """One row per column: nulls, blanks, cardinality, shapes, top values."""
    rows = []
    for col in df.columns:
        s = df[col]
        as_str = s.dropna().astype(str)
        rows.append({
            "column": col,
            "nulls": int(s.isna().sum()),
            "blank": int((as_str.str.strip() == "").sum()),
            "distinct": int(s.nunique(dropna=True)),
            "n_shapes": int(s.map(value_shape).nunique()),
            "padded_whitespace": int((as_str != as_str.str.strip()).sum()),
            "kind": "text" if is_text_column(s) else "field",
            "top_values": "" if is_text_column(s)
                          else ", ".join(f"{k} ({v})" for k, v in as_str.value_counts().head(top).items()),
        })
    return pd.DataFrame(rows).set_index("column")


def value_counts_table(series: pd.Series, top: int = 30) -> pd.DataFrame:
    """Raw distinct values, *unnormalized*, so case/spelling variants show up."""
    vc = series.astype("string").fillna("<null>").value_counts().head(top)
    return pd.DataFrame({"count": vc, "pct": (vc / len(series) * 100).round(1)})


# --------------------------------------------------------------------- numbers
def numeric_by_group(df: pd.DataFrame, value: str, group: str | None = None) -> pd.DataFrame:
    """Range and distribution of a numeric column, optionally split by a group.

    Coercion failures are counted rather than silently dropped.
    """
    num = pd.to_numeric(df[value], errors="coerce")
    frame = pd.DataFrame({"v": num, "raw": df[value],
                          "g": df[group] if group else "all"})
    frame["unparseable"] = frame["v"].isna() & frame["raw"].notna()
    return frame.groupby("g", dropna=False).agg(
        n=("v", "size"),
        unparseable=("unparseable", "sum"),
        min=("v", "min"),
        max=("v", "max"),
        mean=("v", "mean"),
        median=("v", "median"),
        distinct_values=("v", lambda x: sorted(x.dropna().unique().tolist())),
    ).round(2)


# ----------------------------------------------------------------------- dates
def parse_dates_report(series: pd.Series) -> tuple[pd.Series, pd.DataFrame]:
    """Parse with pandas' permissive parser and report what could not be read.

    Exploration only: the pipeline will use explicit per-format rules, but this
    shows the range and which shapes fail.
    """
    parsed = pd.to_datetime(series, errors="coerce", utc=True, format="mixed")
    report = pd.DataFrame({"shape": series.map(value_shape), "ok": parsed.notna()})
    report = report.groupby("shape").agg(count=("ok", "size"), parsed_ok=("ok", "sum"))
    return parsed, report.sort_values("count", ascending=False)


# ------------------------------------------------------------------ duplicates
def duplicate_report(df: pd.DataFrame, id_col: str, text_col: str,
                     key_col: str | None = None, time_col: str | None = None,
                     window_seconds: int = 300) -> dict[str, pd.DataFrame | int]:
    """Several flavours of duplication, from strict to loose.

    - exact rows (every column identical except id)
    - repeated ids
    - repeated text (any merchant)
    - same key + same text within a time window (e.g. double submissions)
    """
    other_cols = [c for c in df.columns if c != id_col]
    norm_text = df[text_col].astype(str).str.strip().str.lower()
    out: dict[str, pd.DataFrame | int] = {
        "exact_dup_rows_excl_id": int(df.duplicated(subset=other_cols).sum()),
        "duplicate_ids": int(df[id_col].duplicated().sum()),
        "rows_with_repeated_text": int(norm_text.duplicated(keep=False).sum()),
    }
    out["most_repeated_texts"] = (
        df.assign(_t=norm_text).groupby("_t").size()
        .sort_values(ascending=False).head(15).rename("count").to_frame()
    )
    if key_col and time_col:
        t = pd.to_datetime(df[time_col], errors="coerce", utc=True, format="mixed")
        frame = df.assign(_k=df[key_col].astype(str).str.strip().str.lower(),
                          _t=norm_text, _ts=t).sort_values("_ts")
        gap = frame.groupby(["_k", "_t"])["_ts"].diff().dt.total_seconds()
        close = frame[gap.notna() & (gap <= window_seconds)]
        out[f"same_key_text_within_{window_seconds}s"] = len(close)
        out["gap_seconds_distribution"] = gap[gap.notna()].describe().to_frame("gap_s")
    return out


# ------------------------------------------------------------------------ text
def text_report(series: pd.Series) -> pd.DataFrame:
    """Length distribution of a free-text column (words)."""
    words = series.fillna("").astype(str).str.split().str.len()
    return words.describe(percentiles=[.01, .05, .25, .5, .75, .95, .99]).to_frame("words").round(1)


def extremes(df: pd.DataFrame, text_col: str, n: int = 10, shortest: bool = True) -> pd.DataFrame:
    lengths = df[text_col].fillna("").astype(str).str.len()
    idx = lengths.nsmallest(n).index if shortest else lengths.nlargest(n).index
    return df.loc[idx]


def detect_languages(series: pd.Series) -> pd.Series:
    """langdetect on each text. Deterministic seed; short texts are unreliable
    and are labelled 'short' instead of guessed."""
    from langdetect import DetectorFactory, detect
    from langdetect.lang_detect_exception import LangDetectException

    DetectorFactory.seed = 0

    def _detect(text) -> str:
        if not isinstance(text, str) or len(text.split()) < 4:
            return "short"
        try:
            return detect(text)
        except LangDetectException:
            return "unknown"

    return series.map(_detect)


# ---------------------------------------------------------------------- volume
def daily_volume(timestamps: pd.Series, by: pd.Series | None = None) -> pd.DataFrame:
    """Records per day, optionally one column per value of `by`."""
    day = timestamps.dt.tz_localize(None).dt.floor("D") if timestamps.dt.tz is not None \
        else timestamps.dt.floor("D")
    if by is None:
        return day.value_counts().sort_index().to_frame("count")
    return pd.crosstab(day, by.fillna("<null>"))


def spike_days(daily: pd.DataFrame, z: float = 3.0, min_count: int = 5) -> pd.DataFrame:
    """Flag (day, series) cells far above that series' own median.

    Uses median + MAD rather than mean/std so a sustained spike doesn't hide
    itself by inflating the baseline.
    """
    med = daily.median()
    mad = (daily - med).abs().median().replace(0, 1)
    score = (daily - med) / (1.4826 * mad)
    flagged = score.stack()
    flagged = flagged[(flagged > z)]
    counts = daily.stack().loc[flagged.index]
    out = pd.DataFrame({"count": counts, "robust_z": flagged.round(1)})
    return out[out["count"] >= min_count].sort_values("robust_z", ascending=False)


# ------------------------------------------------------------ cross-tabulation
def concentration(df: pd.DataFrame, segment: str, by: str, top: int = 10) -> pd.DataFrame:
    """For each value of `by`, what share comes from its top `segment` value?

    High shares mean one segment (cohort, version, merchant...) drives the
    category, i.e. volume may not reflect a platform-wide problem.
    """
    ct = pd.crosstab(df[by].fillna("<null>"), df[segment].fillna("<null>"))
    out = pd.DataFrame({
        "total": ct.sum(axis=1),
        f"top_{segment}": ct.idxmax(axis=1),
        "top_share_pct": (ct.max(axis=1) / ct.sum(axis=1) * 100).round(1),
        f"n_{segment}_values": (ct > 0).sum(axis=1),
    })
    return out.sort_values("top_share_pct", ascending=False).head(top)
