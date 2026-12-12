"""Validate: quality gates on the linked, analysis-ready dataset.

Normalize flags problems instead of failing (decisions.md D5), so a wrong
config would otherwise "succeed" with every date unparseable. This step turns
those flags into pass / warn / fail checks:
- fail  -> the pipeline stops (after writing the report) because results
           would be wrong, e.g. rows lost or most dates unparseable
- warn  -> reported and carried into the docs, the run continues

Thresholds, the expected date window and the reference labels come from the
`validation` block in config/sources.yaml.

LLM output is validated separately, in enrich_llm.py.

Run on its own:  python -m pipeline.validate
Report:          output/validation_report.md
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import yaml

from pipeline.ingest import CONFIG_PATH, OUTPUT_PATH as RAW_UNIFIED_PATH, ROOT, attribute_column
from pipeline.link import UNIFIED_PATH
from pipeline.normalize import read_normalized

REPORT_PATH = ROOT / "output" / "validation_report.md"

log = logging.getLogger(__name__)


class ValidationError(RuntimeError):
    pass


@dataclass
class Check:
    check: str
    scope: str
    status: str  # pass | warn | fail
    value: str
    detail: str = ""


def _rate_status(rate: float, cfg: dict) -> str:
    if rate > cfg["parse_failure_fail"]:
        return "fail"
    return "warn" if rate > cfg["parse_failure_warn"] else "pass"


# -------------------------------------------------------------------- checks
def check_row_counts(raw: pd.DataFrame, unified: pd.DataFrame, sources: list[str]) -> list[Check]:
    out = []
    raw_n, uni_n = raw["source"].value_counts(), unified["source"].value_counts()
    for s in sources:
        r, u = int(raw_n.get(s, 0)), int(uni_n.get(s, 0))
        if r == 0:
            out.append(Check("source not empty", s, "fail", "0 rows", "configured source produced no rows"))
        status = "pass" if r == u else "fail"
        out.append(Check("rows reconcile ingest -> linked", s, status, f"{r} -> {u}"))
    return out


def check_unique_keys(unified: pd.DataFrame) -> list[Check]:
    dups = int(unified["record_key"].duplicated().sum())
    return [Check("record_key unique", "all", "pass" if dups == 0 else "fail", f"{dups} duplicate keys")]


def check_parse_rates(unified: pd.DataFrame, cfg: dict) -> list[Check]:
    out = []
    bad_score = ["unparseable", "out_of_range", "unknown_scale"]
    for s, g in unified.groupby("source"):
        has_id = g["merchant_id_raw"].notna()
        rates = {
            "merchant id unparseable": ((g["merchant_id_status"] == "unparseable").sum(), int(has_id.sum())),
            "timestamp unparseable": ((g["timestamp_status"] == "unparseable").sum(), len(g)),
            "score unusable": (g["score_status"].isin(bad_score).sum(), int(g["score_raw"].notna().sum())),
        }
        for name, (bad, total) in rates.items():
            if total == 0:
                continue
            rate = bad / total
            out.append(Check(name, s, _rate_status(rate, cfg), f"{bad}/{total} ({rate:.1%})"))
    return out


def check_date_window(unified: pd.DataFrame, cfg: dict) -> list[Check]:
    window = cfg["expected_window"]
    start = pd.Timestamp(window["start"], tz="UTC")
    end = pd.Timestamp(window["end"], tz="UTC") + pd.Timedelta(days=1)  # end date inclusive
    margin = pd.Timedelta(hours=cfg["window_margin_hours"])
    ts = unified["timestamp_utc"]
    outside = (ts < start) | (ts >= end)
    beyond_margin = (ts < start - margin) | (ts >= end + margin)
    out = [Check("dates within window (+/- tz margin)", "all",
                 "fail" if beyond_margin.any() else "pass", f"{int(beyond_margin.sum())} beyond margin",
                 f"{window['start']} to {window['end']}, margin {cfg['window_margin_hours']}h")]
    edge = outside & ~beyond_margin
    if edge.any():
        keys = ", ".join(unified.loc[edge, "record_key"].head(5))
        out.append(Check("dates at window edge (UTC only)", "all", "warn", f"{int(edge.sum())} rows",
                         f"outside the window in UTC but within the timezone margin; kept. e.g. {keys}"))
    return out


def check_linking(unified: pd.DataFrame, cfg: dict) -> list[Check]:
    out = []
    for s, g in unified.groupby("source"):
        rate = (g["link_status"] == "unlinked").mean()
        out.append(Check("unlinked share", s, "warn" if rate > cfg["unlinked_warn"] else "pass", f"{rate:.1%}"))
        no_profile = int((g["link_status"] == "linked_no_profile").sum())
        if no_profile:
            out.append(Check("linked without merchant profile", s, "warn", f"{no_profile} rows",
                             "merchant has no record in the profile source; no plan tier/cohort"))
    conflicts = unified.loc[unified["profile_conflict"].astype(str) == "True", "merchant_id"].nunique()
    out.append(Check("merchant attribute conflicts", "all", "warn" if conflicts else "pass", f"{conflicts} merchants"))
    return out


def check_platforms(unified: pd.DataFrame, cfg: dict) -> list[Check]:
    known = set(cfg["known_platforms"])
    unknown = unified["platform"].dropna()
    unknown = unknown[~unknown.isin(known)]
    detail = ", ".join(f"{k} ({v})" for k, v in unknown.value_counts().head(5).items())
    return [Check("platform labels known", "all", "warn" if len(unknown) else "pass", f"{len(unknown)} rows", detail)]


def check_reference_labels(unified: pd.DataFrame, cfg: dict) -> list[Check]:
    """Compare our flags with labels the source system already applied."""
    out = []
    for ref in cfg.get("reference_labels") or []:
        g = unified[unified["source"] == ref["source"]]
        col = attribute_column(ref["source"], ref["field"])
        labelled = g[col].fillna("").str.startswith(ref["startswith"])
        flagged = g[ref["flag_any"]].any(axis=1)
        n = int(labelled.sum())
        if n == 0:
            out.append(Check(f"recall vs '{ref['startswith']}'", ref["source"], "warn", "0 labelled rows",
                             "reference label not found; check config"))
            continue
        recall = (labelled & flagged).sum() / n
        status = "pass" if recall >= ref["min_recall"] else "warn"
        out.append(Check(f"recall vs '{ref['startswith']}'", ref["source"], status,
                         f"{int((labelled & flagged).sum())}/{n} ({recall:.0%})",
                         f"our flags {ref['flag_any']}; {int((flagged & ~labelled).sum())} more flagged than labelled"))
    return out


def check_ai_gate(unified: pd.DataFrame) -> list[Check]:
    leaked = unified["include_in_ai"] & (unified["is_duplicate"] | unified["is_noise"] | ~unified["has_text"])
    return [Check("include_in_ai excludes dup/noise/empty", "all", "fail" if leaked.any() else "pass",
                  f"{int(leaked.sum())} leaked", f"{int(unified['include_in_ai'].sum())} records go to AI")]


# ---------------------------------------------------------------------- main
def load_validation_config(path: Path = CONFIG_PATH) -> tuple[dict, list[str]]:
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    if not config.get("validation"):
        raise ValueError("validation block missing from config")
    return config["validation"], [s["name"] for s in config["sources"]]


def validate(unified: pd.DataFrame, raw: pd.DataFrame, config_path: Path = CONFIG_PATH,
             report_path: Path | None = REPORT_PATH) -> pd.DataFrame:
    cfg, sources = load_validation_config(config_path)
    checks = [
        *check_row_counts(raw, unified, sources),
        *check_unique_keys(unified),
        *check_parse_rates(unified, cfg),
        *check_date_window(unified, cfg),
        *check_linking(unified, cfg),
        *check_platforms(unified, cfg),
        *check_reference_labels(unified, cfg),
        *check_ai_gate(unified),
    ]
    report = pd.DataFrame([c.__dict__ for c in checks])
    counts = report["status"].value_counts().to_dict()
    log.info("validation: %s\n%s", counts, report.to_string(index=False))

    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        lines = ["# Validation report", "",
                 f"Generated by `pipeline/validate.py`. Result: "
                 f"{counts.get('pass', 0)} pass, {counts.get('warn', 0)} warn, {counts.get('fail', 0)} fail.", "",
                 "| Status | Check | Scope | Value | Detail |", "|---|---|---|---|---|"]
        lines += [f"| {r.status.upper()} | {r.check} | {r.scope} | {r.value} | {r.detail} |" for r in report.itertuples()]
        report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        log.info("wrote %s", report_path.relative_to(ROOT))

    failed = report[report["status"] == "fail"]
    if not failed.empty:
        raise ValidationError(f"{len(failed)} check(s) failed: " + "; ".join(
            f"{r.check} [{r.scope}] {r.value}" for r in failed.itertuples()))
    return report


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raw = pd.read_csv(RAW_UNIFIED_PATH, dtype=str, keep_default_na=False, na_values=[""])
    validate(read_normalized(UNIFIED_PATH), raw)
