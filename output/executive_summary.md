# What merchants are telling us

**Merchant feedback points to wrong accounting totals as the top issue to verify, alongside card reader failures on iOS 6.4.2, payout problems at larger multi-register merchants, and online store sync failures in a recent migration cohort.**

Verifying the reports of wrong totals and reconciliations comes first, because they rank highest on severity even though they are uncommon, and their severity has not yet been checked by engineering or finance. Next come problems tied to specific groups: card reader failures that follow the iOS 6.4.2 release, payout problems among merchants with many registers, and sync failures in the legacy_mig_2026_09B migration cohort. The payout problems also link to talk of leaving and to at-risk accounts that satisfied staff surveys would hide.

*Based on 5,000 feedback records from 647 identified merchants, 2026-09-01 to 2026-11-30; 4,585 had usable text. Figures, confidence and limits are computed by code. Titles, "why it matters" and proposed actions are AI-written and checked automatically, and should be reviewed by a person before decisions are made.*

## Findings, most severe first

### 1. Merchants report wrong totals, balances and reconciliations from the system

**Confidence: medium**

- 28 reports from 28 merchants, all rated critical (0.61% of feedback).
- Of 15 subjects, it ranks 1 on severity and 15 on volume.
- They use 23 different wordings and run from 2026-09-07 to 2026-11-17.

**Why it matters:** Wrong end-of-day reports, refund figures or bookkeeping data can flow into merchants' books and be caught by their accountants. That damages trust in the core product.

**Proposed action (Engineering):** Reproduce the reported steps, such as gift card payments, customer returns and the end-of-day Z-report, and check the results with finance. If the errors reproduce, treat them as a top-priority fix.

**What would disprove this:** Reproducing the reported steps and getting correct results.

### 2. Card reader and contactless failures are concentrated on iOS 6.4.2

**Confidence: high**

- 28.0% of feedback from iOS 6.4.2 reports a problem with card readers, compared with 4.5% of all other feedback.
- 197 of the 448 merchants heard from in this group report it (44.0%), compared with 6.7% of other merchants.
- Before this release first appeared (2026-10-20), the rate on the same platform was 4.3%. On other platforms it was 4.6% before and 4.5% after.
- Customers' own theory, "the card reader hardware is faulty", is not well supported: 3 different device models show the same pattern, each with 81.8% to 85.0% of its reports on this release.
- Across all feedback on this subject: 397 reports rated high or critical, from 242 identified merchants.

**Why it matters:** Readers that freeze, drop pairing or time out stop merchants from taking payment at checkout. The rate on this platform rose after the release appeared, and the pattern spans several device models, which weakens the merchants' view that the hardware is faulty.

**Proposed action (Engineering):** Compare device logs and telemetry for reader failures on iOS 6.4.2 against other releases. If the gap holds, prepare a fix or rollback and track whether failures fall.

**What would disprove this:** The same failure rate in device logs or telemetry on other releases, or no improvement after a rollback or fix.

### 3. Payout and deposit problems are concentrated among merchants with many registers

**Confidence: medium**

- 27.2% of feedback from merchants with 6+ registers reports a problem with payouts, compared with 1.5% of all other feedback.
- 46 of the 49 merchants heard from in this group report it (93.9%), compared with 5.7% of other merchants.
- Across all feedback on this subject: 202 reports rated high or critical, from 79 identified merchants.
- 82 of all 121 messages that mention leaving are about this subject.

**Why it matters:** Payout timing, holds and unclear fee lines hit these merchants' cash flow. This subject also dominates messages that mention leaving.

**Proposed action (Payments Operations):** Check operational payout records for merchants with many registers against smaller merchants to see whether holds and delays differ. Then review the payment risk and batch settings that apply to this group.

**What would disprove this:** Operational records showing the same rate of this problem for merchants of other sizes.

### 4. Online store sync failures are concentrated in the legacy_mig_2026_09B migration cohort

**Confidence: high**

- 69.3% of feedback from the September 2026 migration cohort (legacy_mig_2026_09B) reports a problem with online store sync, compared with 1.8% of all other feedback.
- 34 of the 35 merchants heard from in this group report it (97.1%), compared with 9.7% of other merchants.
- Across all feedback on this subject: 169 reports rated high or critical, from 47 identified merchants.

**Why it matters:** When stock, products and web orders do not match between the online store and the POS, merchants risk selling items they do not have. Nearly every merchant heard from in this cohort reports it.

**Proposed action (Onboarding and Migrations):** Compare the configuration and sync error rates of this cohort with other cohorts, with attention to product variants and inventory. If a migration difference is found, correct it across the cohort.

**What would disprove this:** Merchants in this cohort having the same configuration and error rates as merchants in other cohorts.

### 5. Satisfied staff surveys hide merchants who say they may leave

**Confidence: medium**

- 62 merchants have satisfied staff in surveys but have also said they may leave. 46 of them are on Plus or Enterprise plans.
- That is 62 of the 71 merchants with both a sign of leaving and a staff survey, so staff scores alone would miss them. The messages don't say who at the merchant wrote them.
- Where both answered, staff at these merchants average 0.83 and owners 0.65 on a 0 to 1 scale (38 merchants).
- The leading subject for 39 of them is payouts.

**Why it matters:** These merchants look healthy on staff scores, yet they have signalled they may leave, and owners score lower than staff where both answered. They are concentrated in Plus and Enterprise plans, and payouts is their leading subject.

**Proposed action (Account Management):** Check retention data to see whether these merchants renew less often than others. Then reach out to owners directly, starting with Plus and Enterprise accounts with payout complaints.

**What would disprove this:** Retention data showing these merchants renew as often as others.

## Weaker or secondary signals

Worth watching, not acting on yet.

**Inventory and catalog** (low confidence)

- 11 reports from 10 merchants, all rated critical (0.24% of feedback).
- Of 15 subjects, it ranks 2 on severity and 2 on volume.
- They all use the same sentence and run from 2026-09-15 to 2026-11-30.

**Card readers, Android 6.4.1-a** (a secondary pattern)

- 7.8% of feedback from Android 6.4.1-a reports a problem with card readers, compared with 3.4% of other feedback (leaving out iOS 6.4.2).
- 35 of the 250 merchants heard from in this group report it (14.0%), compared with 4.8% of other merchants.

## Set aside on purpose

- **Unverified accusations:** 32 records repeat 4 claims that the company deliberately harms merchants. Nothing in this data can verify them, so they are not reported as findings.
- **No usable detail:** 95 angry messages don't say what went wrong. They count as dissatisfaction, not as evidence of a specific problem.

## Limits

- Severity was assigned by AI from the text and has not been confirmed by engineering or finance.
- Covers only merchants who gave feedback, so it doesn't measure how many merchants are affected overall.
- An association in feedback data. It points to where to investigate and doesn't prove the cause.
- The register bands were chosen after a first look at the data, so the exact cut-off is descriptive.
- A churn signal is something a merchant wrote, not a cancellation.
- Many merchants have only one or two surveys.
- Theme and severity were assigned by AI and have not been checked against human labels.
