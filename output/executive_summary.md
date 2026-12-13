# What merchants are telling us

**Merchant feedback points to concentrated problem areas, card readers on iOS 6.4.2, payouts for merchants with 6+ registers and online store sync for a recent migration cohort, along with a smaller set of severe accounting errors and at-risk accounts that staff surveys do not reveal.**

The card reader, payout and store sync problems are each tightly concentrated in one group of merchants, which gives each a clear place to start investigating. Payouts deserve attention first: the problem is concentrated among merchants with 6+ registers, it dominates talk of leaving, and it is the leading subject for at-risk accounts whose staff report being satisfied. The accounting errors are rare in feedback but uniformly critical, so they need quick verification.

*Based on 5,000 feedback records from 647 identified merchants, 2026-09-01 to 2026-11-30; 4,585 had usable text. Figures, confidence and limits are computed by code. Titles, "why it matters" and proposed actions are AI-written and checked automatically, and should be reviewed by a person before decisions are made.*

## Findings, most severe first

### 1. Rare but critical reports say system totals and reconciliations are wrong

**Confidence: medium**

- 28 reports from 28 merchants, all rated critical (0.61% of feedback).
- Of 15 subjects, it ranks 1 on severity and 15 on volume.
- They use 23 different wordings and run from 2026-09-07 to 2026-11-17.

**Why it matters:** Wrong end-of-day reports, refund totals or bookkeeping sync can lead merchants and their accountants to distrust the system's numbers. Every report on this subject was rated critical, though that rating has not yet been checked by engineering or finance.

**Proposed action (Engineering):** Reproduce the reported cases, such as gift card and partial payments, customer returns and end-of-day Z-report totals, and check whether the results are correct. If the errors reproduce, prioritise a fix and contact the affected merchants.

**What would disprove this:** Reproducing the reported steps and getting correct results.

### 2. Card reader problems are concentrated in iOS 6.4.2 and rose after its release

**Confidence: high**

- 28.0% of feedback from iOS 6.4.2 reports a problem with card readers, compared with 4.5% of all other feedback.
- 197 of the 448 merchants heard from in this group report it (44.0%), compared with 6.7% of other merchants.
- Before this release first appeared (2026-10-20), the rate on the same platform was 4.3%. On other platforms it was 4.6% before and 4.5% after.
- Customers' own theory, "the card reader hardware is faulty", is not well supported: 3 different device models show the same pattern, each with 81.8% to 85.0% of its reports on this release.
- Across all feedback on this subject: 397 reports rated high or critical, from 242 identified merchants.

**Why it matters:** Readers that fail to pair, freeze or time out at checkout block in-person sales. The pattern appears across several device models, which makes the merchant theory of faulty hardware a weaker explanation than the release.

**Proposed action (Engineering):** Compare device logs and telemetry for reader pairing, contactless and Bluetooth failures on iOS 6.4.2 against other releases. If the gap holds, consider a rollback or fix and check whether reports fall.

**What would disprove this:** The same failure rate in device logs or telemetry on other releases, or no improvement after a rollback or fix.

### 3. Payout and settlement problems are concentrated among merchants with 6+ registers and dominate mentions of leaving

**Confidence: medium**

- 27.2% of feedback from merchants with 6+ registers reports a problem with payouts, compared with 1.5% of all other feedback.
- 46 of the 49 merchants heard from in this group report it (93.9%), compared with 5.7% of other merchants.
- Across all feedback on this subject: 202 reports rated high or critical, from 79 identified merchants.
- 82 of all 121 messages that mention leaving are about this subject.

**Why it matters:** Across all feedback, payouts are the leading subject in messages that mention leaving. That points to a retention risk among these merchants.

**Proposed action (Payments Operations):** Check payout and settlement records for merchants with 6+ registers against smaller merchants for holds, delayed weekend deposits and fee line traceability. Where the gap holds, contact the affected accounts directly.

**What would disprove this:** Operational records showing the same rate of this problem for merchants of other sizes.

### 4. Online store sync problems are concentrated in the legacy_mig_2026_09B migration cohort

**Confidence: high**

- 69.3% of feedback from the September 2026 migration cohort (legacy_mig_2026_09B) reports a problem with online store sync, compared with 1.8% of all other feedback.
- 34 of the 35 merchants heard from in this group report it (97.1%), compared with 9.7% of other merchants.
- Across all feedback on this subject: 169 reports rated high or critical, from 47 identified merchants.

**Why it matters:** When stock, product variants and web orders do not match between the online store and the POS, merchants can oversell or lose track of inventory. Nearly every merchant heard from in this cohort reports the problem.

**Proposed action (Onboarding and Migrations):** Compare the configuration and sync error rates of this cohort with other cohorts, focusing on product variants and inventory. If a migration difference shows up, correct it across the cohort.

**What would disprove this:** Merchants in this cohort having the same configuration and error rates as merchants in other cohorts.

### 5. Satisfied staff survey scores hide merchants who have said they may leave

**Confidence: medium**

- 62 merchants have satisfied staff in surveys but have also said they may leave. 46 of them are on Plus or Enterprise plans.
- That is 62 of the 71 merchants with both a sign of leaving and a staff survey, so staff scores alone would miss them. The messages don't say who at the merchant wrote them.
- Where both answered, staff at these merchants average 0.83 and owners 0.65 on a 0 to 1 scale (38 merchants).
- The leading subject for 39 of them is payouts.

**Why it matters:** Many of these accounts are on Plus or Enterprise plans, and staff scores alone would mark them as healthy. Owners at these merchants score lower than staff, and payouts are the leading subject for many of them.

**Proposed action (Account Management):** Check retention data to see whether these merchants renew less often than others. Meanwhile, add written churn signals and owner feedback to account health reviews and contact these accounts, starting with those raising payouts.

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
