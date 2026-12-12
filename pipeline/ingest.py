"""Ingest: load every source in config/sources.yaml onto one shared schema.

This step only reshapes. Values stay raw strings exactly as exported; cleaning
happens in normalize.py. Keeping the raw values lets later steps show
before/after and makes ingestion trivially auditable.

Run on its own:  python -m pipeline.ingest
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Callable

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "sources.yaml"
OUTPUT_PATH = ROOT / "data" / "interim" / "raw_unified.csv"

CANONICAL_FIELDS = ["record_id", "merchant_id", "timestamp", "text",
                    "score", "platform", "app_version"]

log = logging.getLogger(__name__)


# ------------------------------------------------------------------- readers
# One function per file format. Each returns a DataFrame of raw strings whose
# columns are the field paths used in the config (nested JSON -> "a.b").

def read_json(path: Path) -> pd.DataFrame:
    records = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(records, list):
        raise ValueError(f"{path.name}: expected a JSON array of records, got {type(records).__name__}")
    return pd.json_normalize(records, sep=".").astype("string")


def read_csv(path: Path) -> pd.DataFrame:
    # dtype=str: never let pandas coerce ids ("040123" -> 40123), dates or scores.
    # Only truly empty cells become null; literal strings like "NA" are kept as-is.
    return pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""]).astype("string")


READERS: dict[str, Callable[[Path], pd.DataFrame]] = {
    "json": read_json,
    "csv": read_csv,
}


# ------------------------------------------------------------------- mapping
def attribute_column(source: str, field: str) -> str:
    """support_tickets + metadata.plan_tier -> support_tickets__metadata_plan_tier"""
    return f"{source}__{field.replace('.', '_')}"


def map_source(raw: pd.DataFrame, spec: dict) -> pd.DataFrame:
    """Map one source's raw columns onto the canonical schema + its attributes."""
    name = spec["name"]
    fields: dict = spec.get("fields", {})
    attributes: list = spec.get("attributes", []) or []

    unknown = set(fields) - set(CANONICAL_FIELDS)
    if unknown:
        raise ValueError(f"{name}: unknown canonical field(s) in config: {sorted(unknown)}")

    referenced = [f for f in fields.values() if f] + attributes
    missing = [f for f in referenced if f not in raw.columns]
    if missing:
        raise KeyError(f"{name}: config refers to field(s) not in the file: {missing}. "
                       f"Available: {sorted(raw.columns)}")

    out = pd.DataFrame(index=raw.index)
    out["source"] = name
    out["channel"] = spec.get("channel", name)
    out["source_row"] = raw.index  # position in the original file, for traceability
    for canonical in CANONICAL_FIELDS:
        raw_field = fields.get(canonical)
        out[canonical] = raw[raw_field] if raw_field else pd.Series(pd.NA, index=raw.index, dtype="string")
    out["record_key"] = name + ":" + out["record_id"].fillna("row" + out["source_row"].astype(str))
    for attr in attributes:
        out[attribute_column(name, attr)] = raw[attr]

    unmapped = sorted(set(raw.columns) - set(referenced))
    if unmapped:
        log.warning("%s: %d raw field(s) not mapped and dropped: %s", name, len(unmapped), unmapped)
    return out


# ---------------------------------------------------------------------- main
def load_config(path: Path = CONFIG_PATH) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    sources = config.get("sources") or []
    if not sources:
        raise ValueError(f"No sources defined in {path}")
    return sources


def ingest(config_path: Path = CONFIG_PATH, output_path: Path | None = OUTPUT_PATH) -> pd.DataFrame:
    frames = []
    for spec in load_config(config_path):
        fmt = spec["format"]
        if fmt not in READERS:
            raise ValueError(f"{spec['name']}: no reader for format '{fmt}'. Known: {sorted(READERS)}")
        path = ROOT / spec["path"]
        raw = READERS[fmt](path)
        mapped = map_source(raw, spec)
        log.info("%-18s %-5s rows in: %5d  rows out: %5d  (%s)",
                 spec["name"], fmt, len(raw), len(mapped), spec["path"])
        if len(mapped) != len(raw):  # mapping must never drop or add rows
            raise RuntimeError(f"{spec['name']}: row count changed during mapping")
        frames.append(mapped)

    unified = pd.concat(frames, ignore_index=True)

    dup_keys = unified["record_key"].duplicated().sum()
    if dup_keys:
        log.warning("%d duplicate record_key value(s) across sources (handled in normalize/dedup)", dup_keys)
    log.info("total rows: %d from %d source(s)", len(unified), len(frames))

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        unified.to_csv(output_path, index=False)
        log.info("wrote %s", output_path.relative_to(ROOT))
    return unified


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ingest()
