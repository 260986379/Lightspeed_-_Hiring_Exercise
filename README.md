# Feedback Pipeline

Turns 5,000 raw merchant feedback records (support tickets, surveys and app store reviews) into a
ranked, evidence-backed [executive summary](output/executive_summary.md). Code does the cleaning,
matching and statistics; AI reads the text and writes the prose, and its output is checked before use.

Built for the Lightspeed AI Enablement Specialist take-home exercise.

## Setup

Requires Python 3.11 or newer. Check with `python --version`: on an older version, the install fails with
"No matching distribution found".

1. Create and activate a virtual environment:

   ```
   python -m venv .venv
   ```

   Windows (PowerShell): `.\.venv\Scripts\Activate.ps1`<br>
   macOS / Linux: `source .venv/bin/activate`

   If `python` is an older version or isn't found, use `python3` (macOS / Linux) or the `py` launcher (Windows)
   for the first command: `py -0` lists the installed versions, then for example `py -3.13 -m venv .venv`. If PowerShell blocks the activation script, run
   `Set-ExecutionPolicy -Scope Process RemoteSigned` first; it only affects that window.

2. Install the dependencies: `pip install -r requirements.txt`

   To open the exploration notebook as well, install `requirements-notebook.txt` instead.

3. **Optional: add an Anthropic API key.** You don't need one to run the pipeline on the
   three provided files. The AI results for that data are already stored in `output/`, and
   the pipeline reuses them instead of calling the AI again.

   You need a key only if something changes that the stored results don't cover:
   - **New or edited feedback:** only the new texts are sent to the AI for tagging.
   - **Different findings:** if new data or settings change the findings, the AI rewrites the summary.

   To add one, copy `.env.example` to `.env` (ignored by Git) and fill in your key:

   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ```

   If a key is needed but missing, the pipeline stops at that step and says so.

## How to run

1. Put the three provided files in `data/raw/`, keeping their original names. They are not in the
   repo because the data belongs to Lightspeed:
   - `support_tickets.json`
   - `surveys.csv`
   - `app_store_reviews.csv`

2. With the virtual environment active, run the pipeline from the project folder:

   ```
   python run_pipeline.py
   ```

   It takes well under a minute when no AI calls are needed. The validation step reports three warnings on
   the provided files. They are expected and explained in `output/validation_report.md`.

3. Open the result: [`output/executive_summary.md`](output/executive_summary.md).

The summary is already in the repo, so you can read it without running anything. Running
the pipeline on the provided files rebuilds it from the raw data and should give the same result.

Other files you may want to look at:

| File | What it contains |
|---|---|
| `output/findings.json` | Every figure behind the summary, with the IDs of the records it comes from |
| `output/validation_report.md` | Results of the data quality checks |
| `data/processed/feedback_unified.csv` | The cleaned dataset combining all three sources (created by the run) |
| `data/processed/feedback_enriched.csv` | The same dataset with the AI tags added (created by the run) |

If a step fails, the pipeline stops there and says why.

## Architecture

```mermaid
flowchart TD
    raw["Support tickets, surveys, app store reviews"] --> ingest["1. Ingest<br/>combine into one table"]
    ingest --> normalize["2. Normalize<br/>clean values, flag problems"]
    normalize --> link["3. Link<br/>add merchant details"]
    link --> validate{"4. Validate<br/>can we trust the data?"}
    validate -->|no| stop["Stop and report why"]
    validate -->|yes| enrich["5. Enrich (AI)<br/>tag each text"]
    enrich --> analyze["6. Analyze<br/>find and rank problems"]
    analyze --> summarize["7. Summarize (AI)<br/>explain the findings"]
    summarize --> summary["Executive summary"]

    classDef ai fill:#fde7c7,stroke:#b86e00,color:#222
    class enrich,summarize ai
```

Only the two orange steps use AI. **Code handles facts, AI handles language:**

| | Used for | Why |
|---|---|---|
| **Code** | IDs, dates, scores, duplicates, statistics, every figure in the summary | There is one right answer, and it must be the same on every run |
| **AI** | Theme, sentiment and severity of each text; the wording of the summary | Sarcasm, several languages and vague complaints need judgment |

AI output is checked before it is used:
- **Tags:** the AI must quote the text as evidence, and code checks that the quote is really there.
- **Summary:** the AI can't write any numbers. Code adds them, and a second AI call looks for claims
  the findings don't support.

Feedback sources are defined in [`config/sources.yaml`](config/sources.yaml), so adding a similar CSV or
JSON source is mostly a configuration change.

More detail:
- [How the pipeline works](docs/pipeline_structure.md): each step, what it passes on, and how to add a source
- [Data quality](docs/data_quality.md): the problems found in the data and how each is handled
- [Decisions](docs/decisions.md): the choices made, the alternatives and the reasons
- [Exploration notebook](notebooks/exploration.ipynb): how the raw data was checked (optional)

## Some Assumptions

**About the data**

| Assumption | Why it's reasonable |
|---|---|
| `LS-40226`, `ls_040226`, `M-40226` and `40226-POS` are the same merchant | All formats use the same number range, and treating them as one adds no extra merchants |
| Ticket times without a time zone are in UTC | Most tickets that state a time zone use UTC. If this is wrong, a ticket could land on the neighbouring day |
| The same text from the same merchant within 5 minutes was sent twice by accident | In tickets, accidental copies arrive within 82 seconds and the next repeat is over 13 hours later. The rule also catches every duplicate the support team had labelled. Surveys and reviews have no time of day, so there it means the same day |
| App versions ending in `-a` are Android builds | They never appear on iOS |

**About what the results can show**

- The data only covers merchants who gave feedback, so it doesn't show how common a problem is among all merchants.
- Findings show where a problem is concentrated, not what causes it. Each one says what would disprove it.
- The AI's theme and severity tags have not been compared with human judgment. That would be the next step
  before relying on them for decisions.

The evidence behind the data assumptions is in [`docs/data_quality.md`](docs/data_quality.md).
