"""Analyze: turn tagged records into findings. Code only, no LLM.

Every theme is scanned against every dimension with the same thresholds
(config/analysis.yaml), so a finding comes from the method and not from knowing
where to look.

- Merchants are the unit of every significance test, so one merchant writing
  ten times counts once. Record counts are reported next to them.
- A segment is reported only if it is still over-represented after the
  stronger segments for that theme have been removed.
- Vague rants and unverified accusations never count as issues.
- Each finding carries its confidence, its limits, what would disprove it, and
  the keys of the records behind it.

The data only covers merchants who gave feedback, so rates describe feedback,
not the whole customer base, and associations are not proof of cause.

Outputs
- output/findings.json             the only source of numbers for summarize.py
- data/processed/masked_accounts.csv  merchants for account managers to review

Run on its own:  python -m pipeline.analyze
"""
from __future__ import annotations

import json
import logging
import re
from math import exp, lgamma
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from pipeline.enrich_llm import OUTPUT_PATH as ENRICHED_PATH
from pipeline.ingest import ROOT
from pipeline.normalize import read_normalized
from pipeline.profiling import spike_days

CONFIG_PATH = ROOT / "config" / "analysis.yaml"
FINDINGS_PATH = ROOT / "output" / "findings.json"
MASKED_PATH = ROOT / "data" / "processed" / "masked_accounts.csv"

log = logging.getLogger(__name__)

LIMIT_FEEDBACK = "Covers only merchants who gave feedback, so it doesn't measure how many merchants are affected overall."
LIMIT_CAUSE = "An association in feedback data. It points to where to investigate and doesn't prove the cause."
LIMIT_SIZE = "The register bands were chosen after a first look at the data, so the exact cut-off is descriptive."
DISPROOF = {
    "release": "The same failure rate in device logs or telemetry on other releases, or no improvement after a rollback or fix.",
    "platform": "Product telemetry showing the same failure rate on the other platforms.",
    "merchant_onboarding_cohort": "Merchants in this cohort having the same configuration and error rates as merchants in other cohorts.",
    "merchant_plan_tier": "Operational records showing the same rate of this problem on the other plan tiers.",
    "merchant_size": "Operational records showing the same rate of this problem for merchants of other sizes.",
}


# ---------------------------------------------------------------- statistics
def fisher_greater(hit_in: int, n_in: int, hit_out: int, n_out: int) -> float:
    """One-sided Fisher exact test: probability of at least `hit_in` hits inside
    the segment if the segment made no difference."""
    def log_comb(n: int, k: int) -> float:
        return lgamma(n + 1) - lgamma(k + 1) - lgamma(n - k + 1)

    hits, total = hit_in + hit_out, n_in + n_out
    base = log_comb(total, hits)
    return min(1.0, sum(exp(log_comb(n_in, k) + log_comb(n_out, hits - k) - base)
                        for k in range(hit_in, min(hits, n_in) + 1) if hits - k <= n_out))


def ratio(a: float, b: float) -> float | None:
    return round(float(a / b), 1) if b else None


def pct(part: float, whole: float) -> float:
    return round(float(100 * part / whole), 1) if whole else 0.0


# ------------------------------------------------------------------- drivers
def scan(df: pd.DataFrame, theme: str, dimensions: list[str]) -> list[dict]:
    """Compare every value of every dimension with the rest for one theme."""
    out = []
    for dim in dimensions:
        base = df[df[dim].notna()]
        is_hit = base["is_issue"] & (base["ai_theme"] == theme)
        linked = base["merchant_id"].notna()
        units = is_hit[linked].groupby([base.loc[linked, dim], base.loc[linked, "merchant_id"]]).any()
        per_value = units.groupby(level=0).agg(["sum", "size"])
        for value, (hit_in, n_in) in per_value.iterrows():
            hit_out, n_out = per_value["sum"].sum() - hit_in, per_value["size"].sum() - n_in
            inside = base[dim] == value
            rate_in, rate_out = is_hit[inside].mean(), is_hit[~inside].mean()
            out.append({
                "dimension": dim, "segment": str(value),
                "merchants": int(hit_in), "merchants_in_segment": int(n_in),
                "records": int(is_hit[inside].sum()), "records_in_segment": int(inside.sum()),
                "theme_records": int(is_hit.sum()),
                "share_of_theme_pct": pct(is_hit[inside].sum(), is_hit.sum()),
                "rate_pct": pct(rate_in, 1), "rate_elsewhere_pct": pct(rate_out, 1),
                "lift": ratio(rate_in, rate_out),
                "merchant_rate_pct": pct(hit_in, n_in), "merchant_rate_elsewhere_pct": pct(hit_out, n_out),
                "merchant_lift": ratio(hit_in / n_in, hit_out / n_out if n_out else 0),
                "p": fisher_greater(int(hit_in), int(n_in), int(hit_out), int(n_out)),
            })
    return out


def find_drivers(df: pd.DataFrame, theme: str, cfg: dict, n_tests: int) -> tuple[list[dict], list[dict]]:
    """Strongest segment first; remove its records; look again in what is left.

    Returns the drivers, and the segments that looked significant at first but
    disappeared once a stronger driver was removed (overlap, not a cause)."""
    rules, dims = cfg["driver_rules"], list(cfg["dimensions"])

    def passing(pool: pd.DataFrame) -> list[dict]:
        rows = []
        for r in scan(pool, theme, dims):
            r["p_adjusted"] = min(1.0, r.pop("p") * n_tests)
            lifts = [r["lift"], r["merchant_lift"]]
            if (r["p_adjusted"] <= rules["max_adjusted_p"] and r["merchants"] >= rules["min_merchants"]
                    and all(x is None or x >= rules["min_lift"] for x in lifts)):
                rows.append(r)
        return sorted(rows, key=lambda r: r["p_adjusted"])

    first = passing(df)
    drivers, pool, current = [], df, first
    while current and len(drivers) < rules["max_drivers"]:
        top = current[0]
        # rounded for the report: the last digits differ between Python versions
        top["p_adjusted"] = float(f"{top['p_adjusted']:.3g}")
        top["compared_with"] = ("all other feedback" if not drivers else "feedback outside: "
                                + ", ".join(d["segment"] for d in drivers))
        # checked in the same pool the driver was found in
        top["by_source"] = corroboration(pool, theme, top)
        drivers.append(top)
        pool = pool[pool[top["dimension"]].astype("string").ne(top["segment"]).fillna(True)]
        current = passing(pool)
    kept = {(d["dimension"], d["segment"]) for d in drivers + current}
    explained = [{k: r[k] for k in ("dimension", "segment", "lift")} for r in first
                 if (r["dimension"], r["segment"]) not in kept]
    return drivers, explained


def corroboration(df: pd.DataFrame, theme: str, driver: dict) -> dict:
    """Does the driver hold separately in each source that carries the dimension?"""
    out = {}
    for source, g in df[df[driver["dimension"]].notna()].groupby("source"):
        hit = g["is_issue"] & (g["ai_theme"] == theme)
        inside = g[driver["dimension"]].astype(str) == driver["segment"]
        if hit.sum() >= 10 and inside.any() and (~inside).any():
            out[source] = {"rate_pct": pct(hit[inside].sum(), inside.sum()),
                           "rate_elsewhere_pct": pct(hit[~inside].sum(), (~inside).sum()),
                           "lift": ratio(hit[inside].mean(), hit[~inside].mean())}
    return out


def release_timeline(df: pd.DataFrame, theme: str, release: str) -> dict:
    """Separate "new version" from "later in time": compare the release with
    other releases over the same dates, and with its own platform beforehand."""
    start = df.loc[df["release"] == release, "timestamp_utc"].min().floor("D")
    platform = df.loc[df["release"] == release, "platform"].iloc[0]
    hit, after = df["is_issue"] & (df["ai_theme"] == theme), df["timestamp_utc"] >= start

    def rate(mask: pd.Series) -> dict:
        return {"records": int(hit[mask].sum()), "of": int(mask.sum()), "rate_pct": pct(hit[mask].sum(), mask.sum())}

    same = df["platform"] == platform
    return {"first_seen": str(start.date()),
            "this_release": rate(df["release"] == release),
            "same_platform_before": rate(same & ~after),
            "same_platform_other_releases_after": rate(same & after & (df["release"] != release)),
            "other_platforms_before": rate(df["platform"].notna() & ~same & ~after),
            "other_platforms_after": rate(df["platform"].notna() & ~same & after)}


# ---------------------------------------------------------------------- time
def find_change(df: pd.DataFrame, theme: str, rules: dict, rng: np.random.Generator) -> dict | None:
    """Date that best splits the theme's share of feedback into before / after.

    The best split always looks good, so its strength is compared with the best
    split found after shuffling the records."""
    d = df.sort_values("timestamp_utc", kind="stable")
    hit = (d["is_issue"] & (d["ai_theme"] == theme)).to_numpy(float)
    days = (d["timestamp_utc"].dt.floor("D") - d["timestamp_utc"].min().floor("D")).dt.days.to_numpy()
    if hit.sum() < 10:
        return None
    margin = rules["min_days_each_side"]
    candidates = np.arange(margin, days.max() - margin + 2)
    left = np.searchsorted(days, candidates)
    n, p = len(hit), hit.mean()
    spread = np.sqrt(p * (1 - p) * (1 / left + 1 / (n - left)))

    def strength(values: np.ndarray) -> np.ndarray:
        before = np.concatenate([[0], values.cumsum()])[left]
        return np.abs((values.sum() - before) / (n - left) - before / left) / spread

    observed = strength(hit)
    best = int(observed.argmax())
    shuffled = [strength(rng.permutation(hit)).max() for _ in range(rules["permutations"])]
    p_value = (1 + sum(s >= observed[best] for s in shuffled)) / (1 + len(shuffled))
    before, after = hit[:left[best]].mean(), hit[left[best]:].mean()
    lift = max(before, after) / max(min(before, after), 1e-9)
    if p_value > rules["max_p"] or lift < rules["min_lift"]:
        return None
    start = d["timestamp_utc"].min().floor("D") + pd.Timedelta(days=int(candidates[best]))
    return {"date": str(start.date()), "direction": "up" if after > before else "down",
            "before_pct": pct(before, 1), "after_pct": pct(after, 1),
            "times": ratio(max(before, after), min(before, after)), "p": round(p_value, 4)}


def check_spikes(df: pd.DataFrame, rules: dict) -> list[dict]:
    """Busy days per platform: is one theme behind them, or just more of everything?"""
    tickets = df[(df["source"] == "support_tickets")]
    day = tickets["timestamp_utc"].dt.strftime("%Y-%m-%d")
    out = []
    for date, platform in spike_days(pd.crosstab(day, tickets["platform"]), z=rules["min_robust_z"],
                                            min_count=rules["min_count"]).index:
        on_platform = tickets["platform"] == platform
        spike, usual = tickets[on_platform & (day == date)], tickets[on_platform & (day != date)]
        mix, normal = spike["ai_theme"].value_counts(), usual["ai_theme"].value_counts(normalize=True)
        p = min(1.0, len(mix) * min(fisher_greater(int(c), len(spike), int(round(normal.get(t, 0) * len(usual))),
                                                  len(usual)) for t, c in mix.items()))
        out.append({"date": date, "platform": platform, "tickets": len(spike),
                    "usual_tickets_per_day": round(len(usual) / usual["timestamp_utc"].dt.date.nunique(), 1),
                    "merchants": int(spike["merchant_id"].nunique()), "themes": len(mix),
                    "largest_theme": mix.index[0], "largest_theme_tickets": int(mix.iloc[0]),
                    "one_theme_stands_out": bool(p < 0.05)})
    return out


# ------------------------------------------------------- severity and volume
def rank_themes(df: pd.DataFrame) -> list[dict]:
    issues = df[df["is_issue"]]
    rows = []
    for theme, g in df.groupby("ai_theme"):
        i = issues[issues["ai_theme"] == theme]
        severe, critical = i[i["is_severe"]], i[i["ai_severity"] == "critical"]
        rows.append({"theme": theme, "records": len(g), "issue_records": len(i),
                     "issue_merchants": int(i["merchant_id"].nunique()),
                     "severe_records": len(severe), "severe_merchants": int(severe["merchant_id"].nunique()),
                     "critical_records": len(critical), "critical_merchants": int(critical["merchant_id"].nunique()),
                     "churn_records": int(g["ai_churn_risk"].eq(True).sum())})
    out = pd.DataFrame(rows)
    out["volume_rank"] = out["records"].rank(ascending=False, method="min").astype(int)
    # severity first, then merchants affected (decisions.md D24)
    out = out.sort_values(["critical_merchants", "severe_merchants", "issue_merchants"], ascending=False)
    out["severity_rank"] = range(1, len(out) + 1)
    return out.to_dict("records")


def check_priority_labels(df: pd.DataFrame) -> dict:
    """How the support team's own priority compares with the severity of the text."""
    t = df[(df["source"] == "support_tickets") & df["is_issue"]]
    table = pd.crosstab(t["ai_severity"], t["support_tickets__priority"])
    return {sev: {p: int(n) for p, n in row.items()} for sev, row in table.iterrows()}


# ------------------------------------------------------------------ accounts
def find_masked_accounts(full: pd.DataFrame, rules: dict) -> tuple[pd.DataFrame, dict]:
    """Merchants whose staff are happy while there is a severe issue or a churn signal.

    Uses every survey score, including those without text."""
    surveys = full[full["source"].eq("surveys") & full["score_norm"].notna() & full["merchant_id"].notna()]
    owner = surveys["surveys__respondent_role"] == rules["owner_role"]
    tagged = full[full["include_in_ai"] & full["merchant_id"].notna()]
    risky = tagged[tagged["is_severe"] | tagged["ai_churn_risk"].eq(True)]
    m = pd.DataFrame({
        "staff_score": surveys[~owner].groupby("merchant_id")["score_norm"].mean(),
        "owner_score": surveys[owner].groupby("merchant_id")["score_norm"].mean(),
        "severe_records": risky.groupby("merchant_id")["is_severe"].sum(),
        "churn_signals": risky.groupby("merchant_id")["ai_churn_risk"].apply(lambda s: int(s.eq(True).sum())),
        "themes": risky.groupby("merchant_id")["ai_theme"].agg(lambda s: ", ".join(sorted(set(s)))),
    })
    m["plan_tier"] = full.dropna(subset=["merchant_plan_tier"]).groupby("merchant_id")["merchant_plan_tier"].first()
    m["top_theme"] = risky.groupby("merchant_id")["ai_theme"].agg(lambda s: s.value_counts().index[0])
    happy = m["staff_score"] >= rules["min_staff_score"]
    churn = m["churn_signals"].fillna(0) > 0
    masked = m[happy & churn].sort_values(["churn_signals", "severe_records"], ascending=False).reset_index()
    both = m["staff_score"].notna() & m["owner_score"].notna()
    stats = {
        "merchants": len(masked),
        "merchants_with_staff_surveys": int(m["staff_score"].notna().sum()),
        "merchants_with_happy_staff": int(happy.sum()),
        "merchants_with_churn_signal": int(churn.sum()),
        "churn_signal_and_staff_surveys": int((churn & m["staff_score"].notna()).sum()),
        "plus_or_enterprise": int(masked["plan_tier"].isin(["Plus", "Enterprise"]).sum()),
        "top_themes": {k: int(v) for k, v in masked["top_theme"].value_counts().head(4).items()},
        "owner_vs_staff_where_both_exist": {
            "churn_signal": {"merchants": int((both & churn).sum()),
                             "staff": round(float(m.loc[both & churn, "staff_score"].mean()), 2),
                             "owner": round(float(m.loc[both & churn, "owner_score"].mean()), 2)},
            "no_churn_signal": {"merchants": int((both & ~churn).sum()),
                                "staff": round(float(m.loc[both & ~churn, "staff_score"].mean()), 2),
                                "owner": round(float(m.loc[both & ~churn, "owner_score"].mean()), 2)}},
    }
    return masked, stats


# ------------------------------------------------------------------ theories
def check_theories(df: pd.DataFrame, checks: list[dict]) -> list[dict]:
    """Test a customer explanation: is the problem limited to one device model?"""
    out = []
    for c in checks or []:
        g = df[df["is_issue"] & (df["ai_theme"] == c["theme"])]
        top = g["release"].value_counts().index[0]
        models = {}
        for name, pattern in c["models"].items():
            named = g[g["text"].str.contains(pattern, case=False, regex=True) & g["release"].notna()]
            models[name] = {"records": len(named), "on_top_release": int((named["release"] == top).sum()),
                            "on_top_release_pct": pct((named["release"] == top).sum(), len(named))}
        out.append({"theme": c["theme"], "theory": c["theory"], "records": len(g),
                    "records_with_a_customer_theory": int(g["ai_customer_theory"].notna().sum()),
                    "top_release": top, "models": models})
    return out


# --------------------------------------------------------------------- terms
STOPWORDS = set("""a an and are as at be been but by can do does for from get had has have how i if in into is it its
just me my no not of off on only or our out over so that the their them then there they this to up us was we were what
when which while who will with would you your after before until every any all because getting get gets still""".split())


def term_sets(text: pd.Series) -> pd.Series:
    """Words and two-word phrases in each text, without stopwords. A phrase
    needs the two words side by side, with no punctuation or number between."""
    def terms(t: str) -> set[str]:
        found = list(re.finditer(r"[^\W\d_](?:[^\W\d_]|['’-](?=[^\W\d_]))*", t.lower()))
        singles = {m.group() for m in found if len(m.group()) > 2 and m.group() not in STOPWORDS}
        pairs = {f"{a.group()} {b.group()}" for a, b in zip(found, found[1:])
                 if t[a.end():b.start()].isspace() and a.group() in singles and b.group() in singles}
        return singles | pairs
    return text.map(terms)


def distinctive_terms(df: pd.DataFrame, records: pd.Series, theme: pd.Series, rules: dict) -> list[dict]:
    """What a finding's records talk about that other feedback doesn't. Counted
    by code, so the summary can be specific without seeing any feedback."""
    inside, outside = df[records], df[~theme]
    counts = (inside[["terms", "merchant_id", "text"]].explode("terms").groupby("terms")
              .agg(size=("text", "size"), merchants=("merchant_id", "nunique"), texts=("text", "nunique")))
    other = outside["terms"].explode().value_counts()
    rows = []
    for term, n, merchants, texts in counts.itertuples():
        share, share_other = n / len(inside), other.get(term, 0) / len(outside)
        if (share >= rules["min_record_share"] and merchants >= rules["min_merchants"]
                and texts >= rules["min_unique_texts"]
                and share >= rules["min_lift"] * share_other):
            rows.append({"term": term, "records": int(n), "pct": pct(n, len(inside))})
    chosen: list[dict] = []
    for r in sorted(rows, key=lambda r: (" " not in r["term"], -r["records"], r["term"])):  # phrases first
        if not any(set(r["term"].split()) & set(c["term"].split()) for c in chosen):
            chosen.append(r)
    return chosen[:rules["max_terms"]]


# ------------------------------------------------------------------ findings
def confidence(driver: dict, sources: dict) -> str:
    """high: 30+ merchants and the pattern repeats in two or more sources."""
    repeats = sum(s["lift"] is None or s["lift"] >= 2 for s in sources.values())
    if driver["merchants"] >= 30 and repeats >= 2 and repeats == len(sources):
        return "high"
    return "medium" if driver["merchants"] >= 30 or repeats >= 2 else "low"


def keys(records: pd.DataFrame) -> list[str]:
    return sorted(records["record_key"])


def analyze(full: pd.DataFrame, config_path: Path = CONFIG_PATH, findings_path: Path | None = FINDINGS_PATH,
            masked_path: Path | None = MASKED_PATH) -> dict:
    with open(config_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    full = full.copy()
    full["release"] = (full["platform"] + " " + full["app_version"]).where(
        full["platform"].notna() & full["app_version"].notna())
    bands = cfg["size_bands"]
    full["merchant_size"] = pd.cut(pd.to_numeric(full["merchant_register_count"], errors="coerce"),
                                   [0, *(float("inf") if v is None else v for v in bands.values())],
                                   labels=list(bands)).astype("string")
    full["is_issue"] = full["is_actionable"] & full["ai_severity"].isin(cfg["issue_severities"])
    full["is_severe"] = full["is_issue"] & full["ai_severity"].isin(cfg["severe_severities"])
    df = full[full["include_in_ai"]].copy()
    df["terms"] = term_sets(df["text"])
    themes = sorted(df["ai_theme"].unique())
    n_tests = len(themes) * sum(df[d].nunique() for d in cfg["dimensions"])
    rng = np.random.default_rng(0)  # fixed seed: same data, same findings

    findings, changes = [], {}
    for theme in themes:
        change = find_change(df, theme, cfg["change_rules"], rng)
        if change:
            changes[theme] = change
        drivers, explained = find_drivers(df, theme, cfg, n_tests)
        hit = df["is_issue"] & (df["ai_theme"] == theme)
        for d in drivers:
            in_segment = hit & (df[d["dimension"]].astype("string") == d["segment"]).fillna(False)
            d["distinctive_terms"] = distinctive_terms(df, in_segment, df["ai_theme"] == theme, cfg["distinctive_terms"])
            evidence = {**d, "explained_by_stronger_drivers": explained if d is drivers[0] else []}
            if d["dimension"] == "release":
                # before/after only means something if the release appeared mid-period
                timeline = release_timeline(df, theme, d["segment"])
                evidence["appeared_during_period"] = timeline["same_platform_before"]["of"] > 0
                if evidence["appeared_during_period"]:
                    evidence.update(timeline=timeline, change_in_theme=change)
            findings.append({
                "id": f"driver:{theme}:{d['segment']}", "type": "driver", "theme": theme,
                "confidence": confidence(d, d["by_source"]), "evidence": evidence,
                "limits": [LIMIT_CAUSE, LIMIT_FEEDBACK] + [LIMIT_SIZE] * (d["dimension"] == "merchant_size"),
                "would_disprove": DISPROOF[d["dimension"]],
                "record_keys": keys(df[in_segment])})

    ranking = rank_themes(df)
    rare = cfg["rare_severe"]
    for r in ranking:
        g = df[df["is_issue"] & (df["ai_theme"] == r["theme"]) & (df["ai_severity"] == rare["severity"])]
        if g["merchant_id"].nunique() >= rare["min_merchants"] and len(g) / len(df) <= rare["max_record_share"]:
            tickets = g[g["source"] == "support_tickets"]
            findings.append({
                "id": f"rare_severe:{r['theme']}", "type": "rare_severe", "theme": r["theme"],
                "confidence": "medium" if g["text"].nunique() >= rare["min_unique_texts"] else "low",
                "evidence": {"records": len(g), "merchants": int(g["merchant_id"].nunique()),
                             "share_of_feedback_pct": round(100 * len(g) / len(df), 2),
                             "volume_rank": r["volume_rank"], "severity_rank": r["severity_rank"],
                             "themes_ranked": len(ranking), "unique_texts": int(g["text"].nunique()),
                             "distinctive_terms": distinctive_terms(
                                 df, df.index.isin(g.index), df["ai_theme"] == r["theme"], cfg["distinctive_terms"]),
                             "by_source": {k: int(v) for k, v in g["source"].value_counts().items()},
                             "ticket_priority": {k: int(v) for k, v in
                                                 tickets["support_tickets__priority"].value_counts().items()},
                             "ticket_category": {k: int(v) for k, v in
                                                 tickets["support_tickets__category"].value_counts().items()},
                             "releases": int(g["release"].nunique()),
                             "first": str(g["timestamp_utc"].min().date()), "last": str(g["timestamp_utc"].max().date())},
                "limits": ["Severity was assigned by AI from the text and has not been confirmed by engineering or finance.",
                           LIMIT_FEEDBACK],
                "would_disprove": "Reproducing the reported steps and getting correct results.",
                "record_keys": keys(g)})

    masked, masked_stats = find_masked_accounts(full, cfg["masked_accounts"])
    risk = df[df["merchant_id"].isin(masked["merchant_id"]) & df["ai_churn_risk"].eq(True)]
    findings.append({
        "id": "masked_accounts", "type": "masked_accounts", "theme": None, "confidence": "medium",
        "evidence": masked_stats,
        "limits": ["A churn signal is something a merchant wrote, not a cancellation.",
                   "Many merchants have only one or two surveys."],
        "would_disprove": "Retention data showing these merchants renew as often as others.",
        "record_keys": keys(risk)})

    claims = df[df["ai_alleges_intent"].eq(True)]
    vague = df[df["ai_is_specific"].eq(False)]
    out = {
        "scope": {"records": len(full), "records_analyzed": len(df), "issue_records": int(df["is_issue"].sum()),
                  "severe_records": int(df["is_severe"].sum()), "merchants": int(full["merchant_id"].nunique()),
                  "from": str(df["timestamp_utc"].min().date()), "to": str(df["timestamp_utc"].max().date()),
                  "comparisons_tested": n_tests},
        "findings": findings,
        "theme_ranking": ranking,
        "changes_over_time": changes,
        "spikes": check_spikes(df, cfg["spike_rules"]),
        "theory_checks": check_theories(df, cfg.get("theory_checks")),
        "priority_vs_severity": check_priority_labels(df),
        "set_aside": {
            "unverified_accusations": {"records": len(claims), "merchants": int(claims["merchant_id"].nunique()),
                                       "distinct_claims": int(claims["text"].nunique()), "record_keys": keys(claims)},
            "no_detail": {"records": len(vague), "merchants": int(vague["merchant_id"].nunique()),
                          "record_keys": keys(vague)}},
    }
    _log_summary(out)
    if findings_path is not None:
        findings_path.parent.mkdir(parents=True, exist_ok=True)
        findings_path.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        log.info("wrote %s", findings_path.relative_to(ROOT))
    if masked_path is not None:
        masked_path.parent.mkdir(parents=True, exist_ok=True)
        masked.to_csv(masked_path, index=False)
        log.info("wrote %s", masked_path.relative_to(ROOT))
    return out


def _log_summary(out: dict) -> None:
    log.info("scope: %s", out["scope"])
    for f in out["findings"]:
        log.info("[%s] %s: %s", f["confidence"], f["id"],
                 {k: v for k, v in f["evidence"].items() if k != "theme_records"})
    for name in ("changes_over_time", "spikes", "theory_checks", "priority_vs_severity"):
        log.info("%s: %s", name, out[name])
    log.info("ranking:\n%s", pd.DataFrame(out["theme_ranking"]).to_string(index=False))


def read_enriched(path: Path = ENRICHED_PATH) -> pd.DataFrame:
    df = read_normalized(path)
    for col in ["ai_is_sarcastic", "ai_is_specific", "ai_alleges_intent", "ai_churn_risk", "ai_needs_review"]:
        df[col] = df[col].map({"True": True, "False": False})  # stays empty for records not sent to AI
    for col in ["is_actionable", "score_text_conflict"]:
        df[col] = df[col].eq("True")
    return df


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    analyze(read_enriched())
