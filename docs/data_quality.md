# Data quality log

Every data problem found in the three raw exports: how it was found, why it
matters, and how the pipeline handles it.

**How issues were found.** `pipeline/profiling.py` runs the same generic checks
on every source (value formats, nulls, ranges, duplicates, language, volume over
time, concentration). `notebooks/exploration.ipynb` runs them on the raw data,
followed by reading random samples and outliers by hand. The "Evidence" column
points to the notebook section (§). Each fix was then checked against the
normalized output (`python -m pipeline.normalize`).

**Handling principle.** Rules are deterministic (regex, explicit formats,
lookups). Nothing is deleted: problem records get a flag and a reason, raw values
are kept next to clean ones (`*_raw` columns), and later steps read the single
`include_in_ai` switch.

---

## 1. Identifiers and linking

| # | Anomaly | Evidence | Impact | Handling | Result |
|---|---|---|---|---|---|
| 1.1 | **Merchant IDs in 10 formats across sources.** Tickets: `40226` (1,084), `ls_040116` (613), ` LS-40566 ` (383), `M-40356` (176), `040585` (144). Surveys: `LS-40481` (1,052), `ls-40547 ` (244), `40396` (177), `LS_040389` (127). Reviews: `40510-POS` (420), `LS-40579` (234), ` ls_40137 ` (90), `40141` (74). | §3 | Joining on raw IDs links almost nothing: 2,702 "distinct" merchants and only 13 present in all three sources. | `normalize_merchant_id()`: one regex extracts the number, drops leading zeros and outputs `LS-<number>`. | 647 merchants, 405 in all three sources. 0 unparseable IDs. |
| 1.2 | **Leading/trailing whitespace on IDs.** Tickets 383, surveys 244, reviews 90. | §2 | Breaks exact joins silently. | Stripped before matching (part of 1.1). | Covered by 1.1. |
| 1.3 | **182 reviews (18.2%) have no merchant ID.** | §2, §3 | An inner join would silently drop almost a fifth of the reviews. | Kept, `merchant_id_status = missing`. Still used for theme and sentiment analysis, excluded only from merchant-level analysis. | 818 linked, 182 unlinked and retained. |

## 2. Dates and time

| # | Anomaly | Evidence | Impact | Handling | Result |
|---|---|---|---|---|---|
| 2.1 | **Tickets use 5 timestamp formats:** `…T…Z` (1,369), `…T…-05:00` and other negative offsets (316), `2026-10-20 23:37:33` (309), `2026/10/10 12:13:23` (232), `…T…+02:00` and other positive offsets (174). | §4 | Mixed time zones shift records across day boundaries. Naive timestamps have no zone at all. | Explicit format list per source (`timestamp_formats` in `config/sources.yaml`). Everything converted to UTC. Naive timestamps are assumed UTC (`defaults.naive_timezone`) and flagged `timestamp_status = assumed_tz`. | 490 with offsets converted, 541 assumed UTC, 0 unparseable. |
| 2.2 | **Surveys use 2 date formats:** `2026-09-06` (1,355) and `10/08/2026` (245). | §4 | A slash date is ambiguous (10 Aug or 8 Oct?). | Decided from the data: in the slash format the second part exceeds 12 in 142 rows and the first part never does, so it is month-first (`%m/%d/%Y`). | 0 unparseable. |
| 2.3 | **Surveys and reviews have dates only, no time.** | §4 | Can't order same-day records or apply a minutes-based duplicate window. | Flagged `timestamp_status = date_only`. For these sources the duplicate window effectively means "same day". | 2,600 records. |
| 2.4 | **One ticket falls outside the stated window in UTC:** `2026-12-01 04:02` UTC is still Nov 30 in the merchant's local time. | normalize output | Strict window filtering in UTC would drop it. | `validate.py` checks the window with a 14 h margin (the largest UTC offset). Records outside the window in UTC but inside the margin are kept and reported as a warning; only records beyond the margin fail. | Closed: 1 record (`TKT-880776`) kept, reported as a warning. |

## 3. Scores

| # | Anomaly | Evidence | Impact | Handling | Result |
|---|---|---|---|---|---|
| 3.1 | **One `score` column mixes two scales:** NPS 0–10 (839 rows) and CSAT 1–5 (761 rows). | §6 | A naive average gives **5.79**, which means nothing. | Scale selected per row from `survey_type` (`score_scale.by` in config). Output: raw score, `score_type`, a 0–1 `score_norm` and a `score_bucket` (NPS: 0–6 negative, 7–8 neutral, 9–10 positive; CSAT and ratings: 1–2 / 3 / 4–5). Scales are never averaged together. | CSAT **3.95/5**, NPS **7.45/10**, reviews **3.29/5**. 0 out-of-range scores. |
| 3.2 | **124 surveys have a score but no text.** | §2, §8 | Nothing to tag. Sending them to the LLM invites invented content. | Kept for score analysis, `include_in_ai = False`, `exclusion_reason = no_text`. | 124 excluded from AI only. |
| 3.3 | **Score and text contradict each other.** NPS 0 with "best POS move we made this year… Love it!", NPS 10 with "Complete trainwreck… Furious." | §12 | Score-only analysis misreads these merchants. | Not a cleaning problem. The AI step tags sentiment from the text, and the analysis flags records where the text sentiment and the score bucket disagree. | Closed: **36** records flagged `score_text_conflict`. Both signals are kept; neither overwrites the other. |

## 4. Duplicates and noise

| # | Anomaly | Evidence | Impact | Handling | Result |
|---|---|---|---|---|---|
| 4.1 | **Double-submitted tickets:** the same merchant and text again 9–82 s later (median about 50 s). The next-shortest gap is about 13.5 hours, so the two cases are clearly separate. | §7 | Inflates volume and double-counts themes. | `flag_duplicates()`: same source + merchant + score type + normalized text within `dedup_window_seconds` (300 s) of the previous copy. The earliest copy is kept and later copies point to it (`duplicate_of`); ties on identical timestamps are broken by `record_key` so the result is reproducible. | **168** flagged. The support system itself labels 87 tickets "Merged as duplicate submission": **all 87 are caught**, plus 81 that support missed. |
| 4.2 | **Duplicate reviews hidden by ID formats:** the same merchant, day, text and rating, but in two of the three pairs each copy uses a different ID format (`LS-40268` vs ` ls_40268 `). In all three, one copy is from iOS and the other from Android. | normalize output | Only visible after ID normalization. | Same rule as 4.1. | 3 flagged. |
| 4.3 | **Auto-replies and closing messages:** 6 recurring templates, e.g. "[Auto-Reply] … closed for annual inventory count", "Thanks!! That fixed it, you can close this ticket now." | §8 | No feedback content, but they count as tickets and would be tagged as if they were real issues. | `NOISE_PATTERNS` in `normalize.py` (auto-reply markers, close-ticket confirmations), applied to every source. | **127** flagged. All 124 tickets support labels "closed automated reply" are caught. The other 3 (one auto-reply, two closing messages) were filed by support as duplicates. No false positives. |
| 4.4 | **Text repeats heavily across different merchants** (one survey sentence appears 119 times). | §7 | Deduplicating on text alone would delete genuine feedback from different merchants. | Text alone is never a duplicate key. Merchant, score type and time are required. Records without a merchant ID are never deduplicated. | Bonus: the AI step can cache results per unique text, which is cheaper and gives consistent tags. |

## 5. Fields that look meaningful but aren't (or aren't comparable)

| # | Anomaly | Evidence | Impact | Handling |
|---|---|---|---|---|
| 5.1 | **Ticket priority follows category, not severity.** Account, Billing and Inventory tickets are 100% `normal`. General Inquiry is only `low` or `urgent`. | §10 | Ranking issues by `priority` would rank by category. | Kept as an attribute but not used as severity. Severity is assessed separately (AI step plus deterministic signals). |
| 5.2 | **App versions differ by platform.** The `-a` suffix marks the Android build (`6.4.1-a` is the Android build of `6.4.1`). iOS's newest is `6.4.2`, Android's newest is `6.4.1-a`. The 10 Web reviews carry Android version strings. | §5, normalize check | Raw version strings can't be compared across platforms. | `app_version_base` drops the `-a` suffix. The raw version is kept. |
| 5.3 | **About 5–9% of text is French or Spanish in every source.** Tickets: 92 fr / 32 es. Surveys: 92 fr / 33 es. Reviews: 62 fr / 23 es. | §8 | English-only keyword analysis would miss or misread them. | `language` column (langdetect, fixed seed). Non-English text is kept and tagged. |

## 6. Signals to carry into analysis

These are not data errors. They are patterns in the profiling output that the
analysis has to account for before drawing conclusions.

- **eCom tickets come mostly from one onboarding cohort:** 120 of 152 (78.9%) are from `legacy_mig_2026_09B`, while most other categories are spread across all 9 cohorts (§10). Volume alone would point to a platform-wide eCom problem.
- **Payments tickets come from specific segments.** None come from either legacy cohort, about half of `plus_upgrade_2026_Q1`'s tickets are payments, and Plus is the largest tier among payments tickets (§10).
- **Owners score lower than staff:** NPS averages 6.37 for owners vs 7.97 for cashiers (§11). Averaging per account can hide an unhappy decision-maker.
- **Sarcasm** in negative reviews ("Super impressive how effortless they make raising fees…") (§12). Keyword sentiment would read these as positive.
- **Unsupported accusations stated as fact** ("their system artificially injects menu sync lag" near renewal) (§12). These must not appear in summaries as findings.
- **Rants with no detail** ("Total joke of a platform…", "Absolute nightmare today…") (§7–8). Strongly negative but nothing to act on.
- **Version volume spikes are mostly a rollout effect.** 6.4.2 appears from the week of Oct 19, so its daily volume grows with adoption. The right test is category share within each version vs. earlier versions. 6.4.2 does hold 40% of hardware tickets and its reviews average about 2.9 vs about 3.2–3.9 for older versions, so it needs a proper check (§9–10).
- **Android ticket spike on Oct 17–18** (17 and 22 tickets, peak robust z 4.7) (§9). Checked in the analysis step: on the peak day, the 18 tickets left after removing duplicates and noise cover 8 themes and none stands out, so it doesn't point to a single incident.

## 7. Checked and found clean

- Record IDs (`ticket_id`, `survey_id`, `review_id`) are unique and use one format each (§3).
- All 2,400 ticket JSON records share the same top-level and `metadata` keys (§1).
- Categorical labels (category, priority, platform, plan tier, cohort, product area, role) have no case or spelling variants (§5).
- Review language matches `reviewer_locale` in 100% of rows (§8).
- No unparseable or out-of-range scores (§6, normalize output).
- **Withdrawn:** a suspected text-encoding error (`message�turned`) turned out to be a normal em dash (`—`) shown wrongly by the terminal. The data is fine.

## 8. Assumptions

| Assumption | Why it's reasonable | Where it's set |
|---|---|---|
| Timestamps without an offset are UTC. | Most offset timestamps are already `Z`. The effect is at most a day-boundary shift for 541 tickets. | `defaults.naive_timezone` |
| `LS-`, `ls_`, `M-` and `-POS` are cosmetic variants of one merchant ID system. | Every variant falls in the same number range, and including them doesn't change the merchant total (647). | `MERCHANT_ID_PATTERN` |
| A slash date in surveys is month-first. | Shown by the data (see 2.2), not assumed. | `timestamp_formats` |
| Same merchant + score type + text within 5 min of the previous copy is a double submission. | Observed gaps are 9–82 s, the next is about 13.5 hours, and the rule catches all 87 support-labelled duplicates. | `defaults.dedup_window_seconds` |
| The `-a` version suffix marks the Android build. | `-a` versions occur only on Android (plus 10 Web reviews). Plain versions occur only on iOS. | `ANDROID_BUILD_SUFFIX` |
