# AI log

## Tools

| Tool | Used for |
|---|---|
| Claude Code (Anthropic), in VS Code | Planning, writing code, tests and documentation, step by step. I made the decisions on open questions (for example how to treat edited comments, time zones and older versions) and reviewed each step before the next one. |
| Google Gemini 3.5 Flash-Lite (free tier) | The LLM inside the pipeline: classifies the comments. |

## Three things the AI got wrong

### 1. It threw away the older version of a comment

**What happened.** Comment CM000276 is in delivery 2 twice with the same ID and different text. The later version adds "I was nauseous all night". Claude's cleaning code kept only the newest version. The older text survived only as a note in the issue log.

**How I noticed.** I read how the rule handled this comment and asked why both versions were not recorded.

**What changed.** Replaced versions are now kept in the table `comment_revisions`. This also led to a new rule: once a comment has been flagged, an edit can't remove the flag. In the other direction (a side effect deleted by an edit), the first version would have lost the report completely.

### 2. It claimed that 279 comments were cut off by the export

**What happened.** Many comments end in `...`. During planning, Claude took this as text truncated by the export, added an `is_truncated` column and wanted to list it as a data problem.

**How it was noticed.** We compared the texts before building on the claim. 205 of the 242 different `...` texts also exist with another ending, such as `!`, an emoji or `#recommend`. The dots are only one of several random endings; nothing is missing.

**What changed.** The column and the claim were removed (commit `8c66c64`).

### 3. Its prompt made Gemini inconsistent

**What happened.** Claude added a rule to the classification prompt: special situations such as use during pregnancy or with alcohol must be flagged, but *questions* about them must not. Gemini mixed the two up. It flagged some questions like "Can I take it after a glass of wine?" and left almost identical ones unflagged.

**How it was noticed.** The labelled sample showed no error (20 of 20 correct). We only found it by reading all flagged comments that contain no symptom word after the first full run.

**What changed.** The prompt now says that a special situation counts only if it already happened, and has an example for each side. [eval/results.md](eval/results.md) has the numbers before and after.

## Smaller corrections

- The first symptom word list looked complete but missed real side effects in the data, for example thinner skin, metallic taste and "Bauchkrämpfe". Found by reading comments that sound like a reaction but did not match the list.
- The database tests took 47 seconds. Claude guessed the cause wrong twice. Measuring each operation showed that creating and truncating tables is slow on Docker inside WSL. After the fix the same tests took 2 seconds.
- In the first design, a wrong API key would have flagged all 3,400 comments as "needs review". Now it stops the run with a clear message.
