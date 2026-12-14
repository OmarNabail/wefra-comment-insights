# AI Log

## Tools used

| Tool | Purpose |
|---|---|
| Claude Code (Anthropic), in VS Code | Planning and generating code, tests and documentation throughout development. |
| Google Gemini 3.5 Flash-Lite (free tier) | LLM used within the pipeline to classify comments. |

## My contribution: technical decisions, implementation oversight and testing

I used Claude Code as my primary implementation tool. I directed the development process, broke the work into small steps and reviewed and approved each stage before proceeding. For open design questions, I asked Claude to explain the available options and their trade-offs before making a decision. I ran the pipeline and tests myself, manually reviewed classification results and requested corrections when I identified problems or gaps in the implementation.

| Area | Decision and rationale |
|---|---|
| Database | Chose PostgreSQL rather than SQLite from the start because I planned to implement all three bonuses, including the containerized database. |
| Configuration | Externalized configuration and credentials through `.env` rather than hardcoding them in the application. |
| Incremental processing | Used changes in cleaned comment text to determine whether reclassification is necessary, avoiding redundant LLM requests. Compared edit timestamps to prevent older deliveries from overwriting newer comment versions. |
| Edited comments | Preserved previous comment versions and their classification evidence. I proposed quoting the older text responsible for a side-effect flag so that reviewers can understand why an edited comment remains flagged. This was not among Claude's original proposals. |
| Text repair | Supported both Latin-1 and Windows-1252 mojibake rather than handling only the encoding issue observed in the supplied data. |
| Time zones | Interpreted timestamps without an explicit time zone as German local time and documented this assumption in the README. |
| LLM selection | Chose Gemini's free tier. After comparing the quotas displayed in AI Studio, I switched from 2.5 Flash-Lite (20 requests per day) to 3.5 Flash-Lite (500 requests per day). These were the quotas available at the time of selection. |
| Testing | Ran the test suite and pipeline, tested the report and its filters, and manually reviewed approximately 40 classified comments. |
| Quality control | Requested critical reviews at intermediate stages and before submission rather than relying solely on successful test runs. Two of the major corrections below resulted from these reviews. |

## Three significant AI mistakes and how I addressed them

### 1. Historical comment text was discarded

**What happened:** Comment `CM000276` appears twice in delivery 2 with the same ID but different text. The later version adds "I was nauseous all night". Claude's initial cleaning implementation retained only the newest version, while the older text survived only as a note in the issue log.

**How I noticed:** While reviewing the deduplication rule, I questioned why both versions were not preserved as structured records.

**What changed:** Superseded versions are now stored in the `comment_revisions` table (commit `0c33060`). This also led to a new business rule: editing a previously flagged comment must not remove its side-effect flag. I proposed preserving both texts and quoting the relevant historical text in the classification reason when it explains the retained flag. This gives human reviewers access to the evidence behind the decision, even when the current comment no longer contains it.
### 2. Data-cleaning logic was inconsistent with database constraints

**What happened:** Claude reported that the cleaning stage was complete and all tests passed. However, an unknown platform would have been converted to an empty value that the database did not permit, causing the load to fail. Posts and campaigns with unreadable parent references were also discarded entirely, while comments with equivalent problems were retained.

**How I noticed:** During an AI-assisted code review, I identified potential inconsistencies between the cleaning logic and database constraints. I reproduced them through targeted testing with unknown platform values and invalid parent references, confirming that the existing test suite did not cover these cases.

**What changed:** I had both issues corrected before continuing development (commit `5fe7d97`). A row is now skipped only when its own ID is unreadable. An additional test passes malformed rows through the cleaning logic and checks the resulting records against the actual database constraints.

### 3. Side-effect flags could still be lost after an edit

**What happened:** The README stated that a side-effect flag would survive subsequent edits. However, the implementation did not guarantee this in every case. For example, an LLM request failure immediately after an edit could result in the previous verdict being lost. The verdict was stored in only one place, where a subsequent result could overwrite it.

**How I noticed:** During an AI-assisted code review, I identified a potential failure scenario involving edited comments and failed LLM requests. I reproduced it through targeted testing, confirming that a previously flagged comment could lose its flag despite all existing tests passing. This revealed a gap between the documented business rule and the actual implementation.

**What changed:** Historical classification verdicts are now preserved alongside the corresponding comment text (commit `7294b78`). Four regression tests were added that failed before the fix and passed afterward. The correction did not change the classification results for the supplied dataset, but it protects against failure scenarios that the dataset alone did not expose.

## Additional corrections and improvements

- **Unreliable truncation detection:** Claude initially treated 279 comments ending in `...` as truncated exports. Comparing the texts showed that 205 of the 242 distinct texts also appeared with alternative endings, such as `!` or an emoji. This made trailing ellipses an unreliable indicator of truncation, so the corresponding column was removed (commit `8c66c64`).

- **Inconsistent LLM classifications:** The initial prompt produced inconsistent results for similar usage questions, such as "Can I take it after a glass of wine?". The labelled sample did not expose this issue; it emerged during a manual review of flagged comments without a matching symptom term. The prompt was revised, and the before-and-after evaluation results are documented in [eval/results.md](eval/results.md).

- **Incomplete symptom vocabulary:** Reviewing comments that appeared to describe reactions but did not match the initial symptom list revealed missing expressions, including thinner skin, metallic taste and `Bauchkrämpfe`. The vocabulary was extended accordingly.

- **Database test performance:** The database tests initially took 47 seconds. Claude's first two explanations for the slowdown were incorrect. Timing individual operations identified table creation and truncation in Docker under WSL as the bottleneck. After the correction, the same tests took approximately 2 seconds.

- **Invalid API credentials:** The initial design could have marked approximately 3,400 comments as needing review if the API key was invalid. The implementation now fails fast with a clear error message instead of treating a configuration failure as thousands of individual classification failures.

## Verification and limitations

I verified the implementation by running the pipeline and test suite, interacting with the report and manually reviewing a subset of the classifications. The supplied labelled sample and manual review provide useful checks, but neither establishes that the pipeline detects every possible side effect. The classification results are intended to support human review, not replace it.