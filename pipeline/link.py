"""Link: attach merchant context to every record and build the merchant table.

normalize.py already gave every record a canonical merchant id, so linking is a
join, not a matching problem. Only one source (configured as
`merchant_profile`, tickets today) carries merchant details such as plan tier,
register count and onboarding cohort; linking copies those onto surveys and
reviews so cross-source questions become possible.

Rules (see docs/decisions.md D11-D14)
- Left joins only; the row count is asserted unchanged. No record is dropped.
- Records without a merchant id are never guessed (no fuzzy matching).
- Conflicting attribute values: most recent wins, conflict is flagged.
- Only joining happens here; merchant-level metrics belong in analyze.py.

Outputs
- data/processed/feedback_unified.csv  one row per feedback record (analysis-ready)
- data/processed/merchants.csv         one row per merchant

Run on its own:  python -m pipeline.link
"""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd
import yaml

from pipeline.ingest import CONFIG_PATH, ROOT, attribute_column
from pipeline.normalize import OUTPUT_PATH as NORMALIZED_PATH, read_normalized

PROCESSED_DIR = ROOT / "data" / "processed"
UNIFIED_PATH = PROCESSED_DIR / "feedback_unified.csv"
MERCHANTS_PATH = PROCESSED_DIR / "merchants.csv"

log = logging.getLogger(__name__)


def merchant_column(raw_field: str) -> str:
    """metadata.plan_tier -> merchant_plan_tier"""
    return "merchant_" + raw_field.split(".")[-1]


def load_profile_config(path: Path = CONFIG_PATH) -> tuple[str, list[str]]:
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    profile = config.get("merchant_profile") or {}
    source, attributes = profile.get("source"), profile.get("attributes") or []
    if not source or not attributes:
        raise ValueError("merchant_profile.source and merchant_profile.attributes must be set in config")
    specs = {s["name"]: s for s in config["sources"]}
    if source not in specs:
        raise ValueError(f"merchant_profile.source '{source}' is not a configured source")
    missing = [a for a in attributes if a not in (specs[source].get("attributes") or [])]
    if missing:
        raise ValueError(f"merchant_profile attribute(s) {missing} must also be listed under "
                         f"{source}.attributes so ingest carries them through")
    return source, attributes


# ------------------------------------------------------------ merchant table
def build_profiles(df: pd.DataFrame, source: str, attributes: list[str]) -> pd.DataFrame:
    """One row per merchant with its details from the profile source.

    For each attribute the most recent non-null value wins. If a merchant has
    more than one distinct value for any attribute, `profile_conflict` is True
    and `profile_conflict_fields` names them.
    """
    cols = {attribute_column(source, a): merchant_column(a) for a in attributes}
    rows = (df[(df["source"] == source) & df["merchant_id"].notna()]
            .sort_values(["timestamp_utc", "record_key"], kind="stable")
            .rename(columns=cols)[["merchant_id", *cols.values()]])

    grouped = rows.groupby("merchant_id")
    latest = grouped.last()  # last non-null per column, i.e. most recent value
    distinct = grouped.nunique()
    conflict_fields = distinct.gt(1).apply(lambda r: ",".join(r.index[r]), axis=1)
    latest["profile_conflict"] = conflict_fields != ""
    latest["profile_conflict_fields"] = conflict_fields.replace("", pd.NA)
    return latest.reset_index()


def build_coverage(df: pd.DataFrame) -> pd.DataFrame:
    """Per merchant: records per source, which sources, first/last seen."""
    linked = df[df["merchant_id"].notna()]
    counts = (pd.crosstab(linked["merchant_id"], linked["source"])
              .add_prefix("n_"))
    coverage = linked.groupby("merchant_id").agg(
        n_records=("record_key", "size"),
        n_in_ai=("include_in_ai", "sum"),
        n_sources=("source", "nunique"),
        sources=("source", lambda s: "+".join(sorted(set(s)))),
        first_seen=("timestamp_utc", "min"),
        last_seen=("timestamp_utc", "max"),
    )
    return coverage.join(counts).reset_index()


# ---------------------------------------------------------------------- main
def link(df: pd.DataFrame, config_path: Path = CONFIG_PATH,
         unified_path: Path | None = UNIFIED_PATH,
         merchants_path: Path | None = MERCHANTS_PATH) -> tuple[pd.DataFrame, pd.DataFrame]:
    source, attributes = load_profile_config(config_path)

    profiles = build_profiles(df, source, attributes)
    merchants = build_coverage(df).merge(profiles, on="merchant_id", how="left", validate="one_to_one")
    merchants["has_profile"] = merchants["merchant_id"].isin(profiles["merchant_id"])

    profile_cols = [c for c in profiles.columns if c != "merchant_id"]
    unified = df.merge(profiles, on="merchant_id", how="left", validate="many_to_one")
    if len(unified) != len(df):  # left join on a unique key can't change rows; guard anyway
        raise RuntimeError(f"row count changed during linking: {len(df)} -> {len(unified)}")

    unified["link_status"] = "linked"
    unified.loc[unified["merchant_id"].notna() & ~unified["merchant_id"].isin(profiles["merchant_id"]),
                "link_status"] = "linked_no_profile"
    unified.loc[unified["merchant_id"].isna(), "link_status"] = "unlinked"

    _log_summary(unified, merchants, profile_cols)
    for frame, path in [(unified, unified_path), (merchants, merchants_path)]:
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            frame.to_csv(path, index=False)
            log.info("wrote %s", path.relative_to(ROOT))
    return unified, merchants


def _log_summary(unified: pd.DataFrame, merchants: pd.DataFrame, profile_cols: list[str]) -> None:
    status = pd.crosstab(unified["source"], unified["link_status"], margins=True)
    log.info("link status by source:\n%s", status.to_string())
    log.info("merchants: %d total, %d with profile, %d without profile, %d with attribute conflicts",
             len(merchants), merchants["has_profile"].sum(), (~merchants["has_profile"]).sum(),
             merchants["profile_conflict"].fillna(False).sum())
    log.info("merchants by source coverage:\n%s", merchants["sources"].value_counts().to_string())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    link(read_normalized(NORMALIZED_PATH))
