# How the pipeline works

The pipeline turns three raw feedback exports (5,000 records) into an executive
summary in seven steps. Each step reads a file written earlier, does one job and
writes its own output.

This document explains the flow. For the problems found in the data, see
[`data_quality.md`](data_quality.md). For the reasoning behind each choice, see
[`decisions.md`](decisions.md) (referenced here as D1, D2, ...).

## The flow

```mermaid
flowchart TD
    raw["3 raw exports<br/>2,400 tickets · 1,600 surveys · 1,000 reviews"]
    raw --> ingest["1. Ingest<br/>one shared table"]
    ingest -->|raw_unified.csv| normalize["2. Normalize<br/>clean values, flag problems"]
    normalize -->|normalized.csv| link["3. Link<br/>add merchant details"]
    link -->|feedback_unified.csv| validate{"4. Validate<br/>can we trust this data?"}
    ingest -.->|row counts to compare| validate
    validate -->|fail| stop["Pipeline stops"]
    validate -->|pass or warn| enrich["5. Enrich (AI)<br/>tag each unique text"]
    enrich -->|feedback_enriched.csv| analyze["6. Analyze<br/>find and rank patterns"]
    analyze -->|findings.json| summarize["7. Summarize (AI)<br/>write the prose around the figures"]
    summarize --> summary["executive_summary.md"]

    classDef ai fill:#fde7c7,stroke:#b86e00,color:#222
    class enrich,summarize ai
```

Only the two orange steps call an AI model. Everything else is ordinary code.

| Step | Question it answers | Reads | Writes |
|---|---|---|---|
| 1. Ingest | How do three formats become one table? | `data/raw/*` | `data/interim/raw_unified.csv` |
| 2. Normalize | What does each value mean, and is the row usable? | `raw_unified.csv` | `data/interim/normalized.csv` |
| 3. Link | Which merchant is this, and what do we know about it? | `normalized.csv` | `data/processed/feedback_unified.csv`, `merchants.csv` |
| 4. Validate | Is the data good enough to continue? | `feedback_unified.csv`, `raw_unified.csv` | `output/validation_report.md` |
| 5. Enrich | What is each text about, and how serious is it? | `feedback_unified.csv` | `data/processed/feedback_enriched.csv`, `output/llm_tags.jsonl` |
| 6. Analyze | Which problems are concentrated, and where? | `feedback_enriched.csv` | `output/findings.json`, `data/processed/masked_accounts.csv` |
| 7. Summarize | What should an executive take away? | `findings.json` | `output/executive_summary.md`, `summary_draft.json` |

## Four ideas that hold it together

1. **Code handles facts, AI handles language.** IDs, dates, scores and statistics
   have one right answer, so code computes them. Sarcasm, other languages and
   vague complaints need judgment, so AI handles those (D4, D28).
2. **Rows are flagged, never deleted.** All 5,000 records reach the end of step 5.
   A single column, `include_in_ai`, decides which ones are analyzed as text (D5).
3. **Each step adds columns and keeps the earlier ones.** Raw values stay next to
   clean ones, so any result can be traced back to the original record.
4. **Facts about the data live in `config/`, logic lives in `pipeline/`.** Date
   formats, score scales, themes and thresholds can change without editing code.

## Following one record

This example is made up, but it has the shape of a real ticket.

| After | What the record looks like |
|---|---|
| Raw | Merchant ` ls_049999 `, time `2026-11-23T03:26:35-08:00`, "Reader drops pairing every few sales. Must be a dying unit." |
| 1. Ingest | Same values, now in shared columns, with the key `support_tickets:TKT-999999` |
| 2. Normalize | Merchant `LS-49999`, time `2026-11-23 11:26:35 UTC`, not a duplicate, not noise, `include_in_ai = True` |
| 3. Link | Adds the merchant's plan tier, register count and onboarding cohort |
| 4. Validate | Unchanged. The record is counted in the checks |
| 5. Enrich | Theme `payment_terminal`, severity `high`. "Must be a dying unit" is stored as the **customer's theory**, not as a fact |
| 6. Analyze | Counts as one merchant reporting card reader problems on its app release |
| 7. Summarize | Contributes to a figure in the summary. The summary AI never sees its text |

## The steps

### 1. Ingest: one shared table

`config/sources.yaml` says which raw field feeds each shared column (for example,
`description`, `feedback_text` and `review_text` all become `text`). Fields that
only one source has are kept with the source name as a prefix, such as
`support_tickets__priority`.

Nothing is cleaned here. Every value stays a string, so pandas can't quietly turn
`040585` into `40585` (D3).

**Passes on:** one table in which every row has the same core columns and a unique
`record_key`.

### 2. Normalize: clean values and flags

- **Clean:** 11 merchant ID formats become one, dates become UTC, and each score is
  read on its own scale (NPS 0–10, CSAT and ratings 1–5).
- **Flag:** duplicates, auto-replies and rows without text are marked with a reason.

**Passes on:** `merchant_id`, which makes step 3 a simple join, and
`include_in_ai`, which steps 5 and 6 rely on:

| | Records |
|---|---|
| Total | 5,000 |
| Duplicates | −171 |
| Score but no text | −124 |
| Auto-replies and closing messages | −120 |
| **Sent on as `include_in_ai`** | **4,585** |

(127 messages are noise, but 7 of them are also duplicates and are counted there.)

### 3. Link: add merchant details

Only tickets carry plan tier, register count and onboarding cohort. This step
copies those onto the same merchant's surveys and reviews. Without it, step 6
could only compare merchant groups using tickets.

| `link_status` | Records | Meaning |
|---|---|---|
| `linked` | 4,762 | Merchant known, details added |
| `linked_no_profile` | 56 | Merchant known, but it has no ticket to take details from |
| `unlinked` | 182 | Review with no merchant ID. Kept, never guessed (D11) |

**Passes on:** the unified, analysis-ready dataset. `merchants.csv` (one row per
merchant) is there for reference; no later step reads it.

### 4. Validate: the gate before AI

Normalize flags bad values without stopping, so a wrong setting could make every
date unreadable and the run would still "succeed". This step catches that. It
checks that no rows were lost, that values parsed, that dates fall in the expected
period, and that our duplicate and noise rules agree with the support team's own
labels (D15, D16).

- **Fail:** the report is written and the pipeline stops, before any AI cost.
- **Warn:** the issue is reported and the run continues.

**Passes on:** nothing new. It changes no data; it only decides whether to go on.

### 5. Enrich: AI tags each text

The 4,585 records contain only 631 unique texts, so each text is tagged once and
the tags are copied to every record with that text (D20). The tags include theme,
sentiment, severity, sarcasm and churn risk.

How the tags are kept reliable:
- The AI sees **only the text**, not the score, category or app version. Those stay
  independent, so they can be compared with the tags later (D17).
- It must quote the text as evidence. Code checks that the quote is really there
  and rejects tags that contradict each other (D19).
- Themes name the subject, never the cause (D21).
- Code, not the AI, decides `is_actionable`. Vague rants, praise and unproven
  accusations don't qualify.

Tags are stored in `output/llm_tags.jsonl`, so a rerun on the same data needs no
API key.

**Passes on:** the full dataset with tags. From here on, free text can be counted.

### 6. Analyze: from tags to findings

This is where steps 3 and 5 meet: **theme** (from the AI) is compared with
**segment** (release, platform, cohort, plan tier, merchant size).

A record counts as an **issue** if it is actionable and at least medium severity.
Then the code looks for:

- **Drivers:** is a theme much more common in one segment? All 420 theme and segment
  pairs get the same test. Merchants are counted rather than records, and weaker
  segments that only overlap with a stronger one are dropped (D22, D23).
- **Rare but severe problems:** critical reports that a volume ranking would bury (D24).
- **Masked accounts:** merchants whose staff are happy in surveys but who have also
  said they may leave.
- **Context:** changes over time, busy days, and whether customers' own theories
  hold up.

Each finding records its confidence, its limits, what would disprove it and the
keys of the records behind it (D25).

**Passes on:** `findings.json`, the only source of numbers for the summary (D26).

### 7. Summarize: from findings to a readable page

Code and AI split the work:

| Code writes | AI writes |
|---|---|
| Every figure, confidence level and limit | Headline, overview and titles |
| Weaker signals and what was set aside | Why each finding matters, and a proposed action |

The AI sees the findings, not the feedback, and may not use numbers. Code checks
its wording, then a second AI call looks for statements the findings don't support.
If drafts keep failing, no summary is written (D28, D29).

The approved draft is reused until the findings or settings change (D30).

## What depends on what

| If this is wrong... | ...this is what suffers |
|---|---|
| Merchant ID cleaning (2) | Linking fails, so cohort, plan and size findings disappear |
| Duplicate and noise flags (2) | Themes are inflated and AI calls are wasted |
| Merchant details (3) | Cohort, plan and size comparisons are wrong |
| AI theme or severity (5) | The wrong findings are found or ranked first. No later check compares tags with human judgment, so **this is the weakest link** |
| Thresholds (6) | Findings appear or disappear |

## Running it

- **Everything:** `python run_pipeline.py`. It stops at the first step that fails.
- **One step:** `python -m pipeline.<step>`, for example `python -m pipeline.analyze`.
  This works because each step reads its input from a file. (Step 5's module is
  `enrich_llm`.)

`pipeline/profiling.py` is not a step. It holds the checks used to explore the data
in `notebooks/exploration.ipynb`, and steps 2 and 6 reuse two of them (language
detection and busy-day detection).

## Adding a new source

For a CSV or JSON file, add an entry to `config/sources.yaml` with its field mapping,
date formats and score scale. Steps 1 to 5 then handle it like the others, and its
records join the driver scan in step 6. New texts need an API key to be tagged.

Code changes are needed for:
- **A new file format:** one reader function in `ingest.py`.
- **A new merchant ID style or score type:** a small rule in `normalize.py`.
- **Two source-specific analyses:** masked accounts reads only `surveys`, and busy
  days reads only `support_tickets`.
