"""Summarize: turn findings.json into a summary executives can read.

Code writes every fact, figure, confidence level and caveat. The LLM writes only
the connecting prose: titles, why a finding matters, and a proposed action.

Guardrails
- The model sees the computed findings, never the feedback.
- Its prose may contain no numbers. Figures sit next to it in sentences built by
  code, so a figure can be neither invented nor attached to the wrong claim.
- Exactly one entry per finding, and an owner from a fixed list.
- Wording that claims a proven cause is rejected.
- Low-confidence findings never reach the model. Code lists them separately.
- A second, separate AI call compares every statement with the findings and lists
  what they don't support. It catches what patterns can't ("did not happen
  before" when the rate was low but not zero).
- A rejected draft is sent back with the reasons. If it still fails, the step
  stops and no summary is written.
The reviewer is an AI too and can miss things, so a person should still read the
summary before it is shared.

The draft is stored in output/summary_draft.json with a fingerprint of everything
that produced it. While that is unchanged, reruns cost nothing and need no key.
The stored draft is checked again on every run.

Run on its own:  python -m pipeline.summarize
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Literal

import anthropic
import yaml
from pydantic import BaseModel, create_model

from pipeline.analyze import FINDINGS_PATH
from pipeline.enrich_llm import load_config as load_enrichment_config
from pipeline.ingest import ROOT
from pipeline.settings import get_api_key

CONFIG_PATH = ROOT / "config" / "summary.yaml"
DRAFT_PATH = ROOT / "output" / "summary_draft.json"
SUMMARY_PATH = ROOT / "output" / "executive_summary.md"

log = logging.getLogger(__name__)

INSTRUCTIONS = """You write the prose for a summary of merchant feedback about a point-of-sale, payments and online-store product. Readers are executives in product, support and operations.

You receive findings computed from the data. Every figure is already printed next to your text, so your job is meaning, not measurement.

Rules:
- Use no numbers, in digits or words, and no quantity words such as most, half or double. The only exception is a name that contains digits, such as a version, copied exactly as given.
- Use only what the findings say. Add no product details, causes, customers, costs or events that are not there. common_terms are words frequent in the underlying feedback: use them to be specific about the subject, not as evidence of a cause. They are fragments: if you are unsure what one means, leave it out, and never infer timing, frequency or a process from it.
- This is feedback data. It shows where problems are reported, not why they happen. Write "points to", "is concentrated in" or "follows", and never state a cause as established. Never use the words confirm, confirmed, prove, caused or due to.
- Don't overstate. A low rate is not zero: never write that something did not happen elsewhere or before. Don't say who wrote a message or why unless the findings do.
- Plain, direct English. Short sentences. No hype, no jargon, no internal field names.

headline: one sentence with the main message across all findings.
overview: two or three sentences on how the findings fit together and what deserves attention first. The findings are listed in order of priority, most severe first. Keep to that order: the first finding deserves attention first, and no later finding may be presented as more urgent. If the first finding still needs verifying, say that verifying it comes first.
findings: one entry per finding, using its id.
- title: a short statement of the finding, not a topic label.
- why_it_matters: one or two sentences on the business consequence that follows from the finding.
- proposed_action: one or two sentences with a concrete next step, starting with how to verify the finding when it is not yet established.
- owner: the team best placed to take that step."""

REVIEW_INSTRUCTIONS = """You check an executive summary against the findings it was written from. Be strict about facts and relaxed about style.

List every statement in the draft that
- contradicts a fact, or is stronger than it (for example "did not occur" when the rate was low but not zero, or a cause stated as established);
- adds a detail the findings don't contain: timing, a process, a product part, who wrote or said something, a motive, an event;
- attributes something to the wrong group;
- contradicts the order of priority: the findings are listed most severe first, so no later finding may be presented as more urgent than an earlier one.

Do not list proposed next steps, plainly hedged business consequences ("can lead to", "could"), reasonable paraphrases of the facts or common_terms, missing figures, or matters of style. common_terms are words frequent in the feedback, so mentioning them as subjects is supported.

Quote each statement exactly and explain the problem in one sentence. Return an empty list if there is nothing to report."""


# --------------------------------------------------------------------- facts
def label(cfg: dict, kind: str, name: str) -> str:
    return cfg[kind].get(name, name.replace("_", " ") if kind == "theme_labels" else name)


def facts(finding: dict, data: dict, cfg: dict) -> list[str]:
    """The figures for one finding, as sentences. The only place numbers enter."""
    e, theme = finding["evidence"], finding["theme"]
    rank = next((r for r in data["theme_ranking"] if r["theme"] == theme), None)
    if finding["type"] == "driver":
        topic, segment = label(cfg, "theme_labels", theme), label(cfg, "segment_labels", e["segment"])
        others = "all other feedback" if e["compared_with"] == "all other feedback" else f"other feedback (leaving out {e['compared_with'].removeprefix('feedback outside: ')})"
        out = [f"{e['rate_pct']}% of feedback from {segment} reports a problem with {topic}, "
               f"compared with {e['rate_elsewhere_pct']}% of {others}.",
               f"{e['merchants']} of the {e['merchants_in_segment']} merchants heard from in this group report it "
               f"({e['merchant_rate_pct']}%), compared with {e['merchant_rate_elsewhere_pct']}% of other merchants."]
        if "timeline" in e:
            t = e["timeline"]
            out.append(f"Before this release first appeared ({t['first_seen']}), the rate on the same platform was "
                       f"{t['same_platform_before']['rate_pct']}%. On other platforms it was "
                       f"{t['other_platforms_before']['rate_pct']}% before and {t['other_platforms_after']['rate_pct']}% after.")
        for c in data["theory_checks"]:
            if c["theme"] == theme and c["top_release"] == e["segment"]:
                shares = [m["on_top_release_pct"] for m in c["models"].values()]
                out.append(f"Customers' own theory, \"{c['theory'].lower()}\", is not well supported: {len(shares)} different "
                           f"device models show the same pattern, each with {min(shares)}% to {max(shares)}% of its "
                           f"reports on this release.")
        out.append(f"Across all feedback on this subject: {rank['severe_records']} reports rated high or critical, "
                   f"from {rank['severe_merchants']} identified merchants.")
        if rank["churn_records"]:
            total = sum(r["churn_records"] for r in data["theme_ranking"])
            out.append(f"{rank['churn_records']} of all {total} messages that mention leaving are about this subject.")
        return out
    if finding["type"] == "rare_severe":
        return [f"{e['records']} reports from {e['merchants']} merchants, all rated critical "
                f"({e['share_of_feedback_pct']}% of feedback).",
                f"Of {e['themes_ranked']} subjects, it ranks {e['severity_rank']} on severity and {e['volume_rank']} on volume.",
                ("They all use the same sentence" if e["unique_texts"] == 1 else
                 f"They use {e['unique_texts']} different wordings") + f" and run from {e['first']} to {e['last']}."]
    if finding["type"] == "masked_accounts":
        with_churn, n = e["merchants"], e["churn_signal_and_staff_surveys"]
        owners = e["owner_vs_staff_where_both_exist"]["churn_signal"]
        top = next(iter(e["top_themes"]))
        return [f"{with_churn} merchants have satisfied staff in surveys but have also said they may leave. "
                f"{e['plus_or_enterprise']} of them are on Plus or Enterprise plans.",
                f"That is {with_churn} of the {n} merchants with both a sign of leaving and a staff survey, "
                f"so staff scores alone would miss them. The messages don't say who at the merchant wrote them.",
                f"Where both answered, staff at these merchants average {owners['staff']} and owners {owners['owner']} "
                f"on a 0 to 1 scale ({owners['merchants']} merchants).",
                f"The leading subject for {e['top_themes'][top]} of them is {label(cfg, 'theme_labels', top)}."]
    raise ValueError(f"no fact template for finding type {finding['type']!r}")


def split_findings(data: dict) -> tuple[list[dict], list[dict]]:
    """Main findings in severity order, and the weaker signals code lists itself."""
    order = {r["theme"]: r["severity_rank"] for r in data["theme_ranking"]}
    ranked = sorted(data["findings"], key=lambda f: order.get(f["theme"], len(order) + 1))

    def is_main(f: dict) -> bool:
        first_driver = f["type"] != "driver" or f["evidence"]["compared_with"] == "all other feedback"
        return f["confidence"] != "low" and first_driver

    return [f for f in ranked if is_main(f)], [f for f in ranked if not is_main(f)]


# --------------------------------------------------------------------- draft
def build_schema(cfg: dict) -> type[BaseModel]:
    entry = create_model("Entry", id=(str, ...), title=(str, ...), why_it_matters=(str, ...),
                         proposed_action=(str, ...), owner=(Literal[tuple(cfg["owners"])], ...))
    return create_model("Draft", headline=(str, ...), overview=(str, ...), findings=(list[entry], ...))


class Issue(BaseModel):
    statement: str
    problem: str


class Review(BaseModel):
    unsupported: list[Issue]


def build_brief(main: list[dict], data: dict, cfg: dict) -> list[dict]:
    return [{"id": f["id"], "subject": cfg["themes"].get(f["theme"], "Accounts at risk that staff surveys hide"),
             "confidence": f["confidence"], "facts": facts(f, data, cfg),
             "common_terms": [t["term"] for t in f["evidence"].get("distinctive_terms", [])],
             "limits": f["limits"], "would_disprove": f["would_disprove"]} for f in main]


def find_problems(draft: dict, main: list[dict], cfg: dict) -> list[str]:
    """Deterministic checks on the prose. Empty list = accepted."""
    problems = []
    if sorted(e["id"] for e in draft["findings"]) != sorted(f["id"] for f in main):
        problems.append("findings: return exactly one entry for each finding id")
    texts = {"headline": draft["headline"], "overview": draft["overview"]}
    for e in draft["findings"]:
        texts.update({f"{e['id']} {k}": e[k] for k in ("title", "why_it_matters", "proposed_action")})
    # names of segments may contain digits ("iOS 6.4.2"); nothing else may
    names = [n for f in main if f["type"] == "driver" for n in
             (label(cfg, "segment_labels", f["evidence"]["segment"]), f["evidence"]["segment"])]
    for where, text in texts.items():
        if not text.strip():
            problems.append(f"{where}: empty")
        bare = text
        for name in sorted(names, key=len, reverse=True):
            bare = re.sub(rf"(?<![\w.]){re.escape(name)}(?![\w]|\.\d)", " ", bare, flags=re.IGNORECASE)
        for kind, pattern in (("number", r"\S*\d\S*"),
                              ("quantity word", rf"\b(?:{'|'.join(cfg['banned_quantities'])})\b"),
                              ("claim of proven cause", rf"\b(?:{'|'.join(cfg['banned_claims'])})\b")):
            for hit in re.findall(pattern, bare, flags=re.IGNORECASE):
                problems.append(f"{where}: {kind} not allowed: {hit!r}")
    return problems


def fingerprint(brief: list[dict], cfg: dict) -> str:
    """Changes when the findings, model, prompt or rules change."""
    content = json.dumps([brief, cfg, INSTRUCTIONS, REVIEW_INSTRUCTIONS], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


def review_draft(client: anthropic.Anthropic, draft: dict, brief: list[dict], cfg: dict) -> tuple[list[str], object]:
    """Independent check: the reviewer sees the findings and the draft, not the
    writer's instructions or earlier attempts."""
    content = json.dumps({"findings": brief, "draft": draft}, indent=1, ensure_ascii=False)
    response = client.messages.parse(model=cfg["model"], max_tokens=cfg["max_tokens"], system=REVIEW_INSTRUCTIONS,
                                     output_config={"effort": cfg["effort"]}, output_format=Review,
                                     messages=[{"role": "user", "content": content}])
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise RuntimeError(f"review failed: model stopped with {response.stop_reason!r}")
    return [f"unsupported: {i.statement!r}: {i.problem}" for i in response.parsed_output.unsupported], response.usage


def write_draft(brief: list[dict], main: list[dict], cfg: dict) -> tuple[dict, dict]:
    client = anthropic.Anthropic(api_key=get_api_key(), max_retries=5)
    messages = [{"role": "user", "content": json.dumps(brief, indent=1, ensure_ascii=False)}]
    usage, problems = {"attempts": 0, "input_tokens": 0, "output_tokens": 0}, []
    for attempt in range(1, cfg["max_attempts"] + 1):
        response = client.messages.parse(model=cfg["model"], max_tokens=cfg["max_tokens"], system=INSTRUCTIONS,
                                         output_config={"effort": cfg["effort"]}, messages=messages,
                                         output_format=build_schema(cfg))
        usage = {"attempts": attempt, "input_tokens": usage["input_tokens"] + response.usage.input_tokens,
                 "output_tokens": usage["output_tokens"] + response.usage.output_tokens}
        if response.stop_reason != "end_turn" or response.parsed_output is None:
            raise RuntimeError(f"no usable summary: model stopped with {response.stop_reason!r}")
        draft = response.parsed_output.model_dump()
        problems = find_problems(draft, main, cfg)
        review, review_usage = review_draft(client, draft, brief, cfg)
        problems += review
        usage["input_tokens"] += review_usage.input_tokens
        usage["output_tokens"] += review_usage.output_tokens
        if not problems:
            return draft, usage
        log.warning("draft %d rejected: %s", attempt, problems)
        messages += [{"role": "assistant", "content": response.content},
                     {"role": "user", "content": "Rejected by automatic checks. Correct only the statements listed and "
                                                 "keep everything else word for word. Return the full version:\n- "
                                                 + "\n- ".join(problems)}]
    raise RuntimeError(f"summary still fails the checks after {cfg['max_attempts']} attempts: {problems}")


# -------------------------------------------------------------------- render
def render(draft: dict, main: list[dict], weaker: list[dict], data: dict, cfg: dict) -> str:
    s, aside = data["scope"], data["set_aside"]
    prose = {e["id"]: e for e in draft["findings"]}
    out = ["# What merchants are telling us", "", f"**{draft['headline']}**", "", draft["overview"], "",
           f"*Based on {s['records']:,} feedback records from {s['merchants']} identified merchants, {s['from']} to "
           f"{s['to']}; {s['records_analyzed']:,} had usable text. Figures, confidence and limits are computed by code. "
           f"Titles, \"why it matters\" and proposed actions are AI-written and checked automatically, and should be "
           f"reviewed by a person before decisions are made.*", "", "## Findings, most severe first"]
    for i, f in enumerate(main, 1):
        p = prose[f["id"]]
        out += ["", f"### {i}. {p['title']}", "", f"**Confidence: {f['confidence']}**", "",
                *[f"- {x}" for x in facts(f, data, cfg)], "",
                f"**Why it matters:** {p['why_it_matters']}", "",
                f"**Proposed action ({p['owner']}):** {p['proposed_action']}", "",
                f"**What would disprove this:** {f['would_disprove']}"]
    if weaker:
        out += ["", "## Weaker or secondary signals", "", "Worth watching, not acting on yet."]
        for f in weaker:
            name = label(cfg, "theme_labels", f["theme"])
            where = f", {label(cfg, 'segment_labels', f['evidence']['segment'])}" if f["type"] == "driver" else ""
            reason = "low confidence" if f["confidence"] == "low" else "a secondary pattern"
            out += ["", f"**{name[0].upper()}{name[1:]}{where}** ({reason})", "",
                    *[f"- {x}" for x in facts(f, data, cfg)[:2 if f['type'] == 'driver' else None]]]
    a, v = aside["unverified_accusations"], aside["no_detail"]
    out += ["", "## Set aside on purpose", "",
            f"- **Unverified accusations:** {a['records']} records repeat {a['distinct_claims']} claims that the company "
            f"deliberately harms merchants. Nothing in this data can verify them, so they are not reported as findings.",
            f"- **No usable detail:** {v['records']} angry messages don't say what went wrong. They count as "
            f"dissatisfaction, not as evidence of a specific problem.",
            "", "## Limits", ""]
    out += [f"- {x}" for x in dict.fromkeys(x for f in main for x in f["limits"])]
    out += ["- Theme and severity were assigned by AI and have not been checked against human labels."]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------- main
def summarize(findings_path: Path = FINDINGS_PATH, config_path: Path = CONFIG_PATH,
              draft_path: Path = DRAFT_PATH, summary_path: Path = SUMMARY_PATH) -> str:
    data = json.loads(findings_path.read_text(encoding="utf-8"))
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    cfg["themes"] = load_enrichment_config()["themes"]  # what each theme means
    main, weaker = split_findings(data)
    brief = build_brief(main, data, cfg)
    key = fingerprint(brief, cfg)

    stored = json.loads(draft_path.read_text(encoding="utf-8")) if draft_path.exists() else {}
    if stored.get("fingerprint") == key:
        log.info("findings unchanged: reusing the stored draft, no API call")
        draft = stored["draft"]
        problems = find_problems(draft, main, cfg)
        if problems:
            raise RuntimeError(f"stored draft fails the checks (edited by hand?): {problems}")
    else:
        log.info("findings or settings changed: asking %s for a new draft", cfg["model"])
        draft, usage = write_draft(brief, main, cfg)
        log.info("draft accepted: %s", usage)
        draft_path.parent.mkdir(parents=True, exist_ok=True)
        draft_path.write_text(json.dumps({"fingerprint": key, "model": cfg["model"], "usage": usage, "draft": draft},
                                         indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    text = render(draft, main, weaker, data, cfg)
    summary_path.write_text(text, encoding="utf-8")
    log.info("wrote %s", summary_path.relative_to(ROOT))
    return text


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    summarize()
