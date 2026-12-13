# Bonus A: checking the AI

Model: `gemini-3.5-flash-lite`. Repeat with `python eval/evaluate_labels.py --provider gemini` (one AI request).
The full output per prompt version is in [runs/](runs/).

## Result

| Check | First prompt | Improved prompt |
|---|---|---|
| WEFRA's sample: topic | 20 of 20 | 20 of 20 |
| WEFRA's sample: sentiment | 20 of 20 | 19 of 20 |
| WEFRA's sample: side-effect flag | 20 of 20 | 20 of 20 |
| Our tricky cases: side effects found by the AI alone | 19 of 19 | 19 of 19 |
| Our tricky cases: false alarms of the AI alone | 0 of 13 | 0 of 13 |
| Real questions about pregnancy, alcohol, other medicines or children, wrongly flagged | **13 of 205** | **0 of 205** |

## Why more than the sample

The sample has 20 comments and only 3 side effects, and all of them are easy. A perfect score on it says little
about the rule that matters: never miss a side effect. So we wrote 32 harder comments
([adversarial_cases.csv](adversarial_cases.csv)): a side effect hidden in spam or a price complaint, described without
naming a symptom, denied by the writer, or experienced by someone else. The expected answers were written before the AI
saw them. None of the comments, and none of the sample, is in the prompt.

## Where it went wrong, and why

**Questions were flagged as side effects (fixed).** "Can I take it after a glass of wine?" was sometimes flagged and
sometimes not. The prompt asked for special situations (alcohol, pregnancy) to be flagged and only mentioned later
that questions are different. It now says that a situation counts only if it already happened. The number of comments
flagged by the AI fell from 160 to 147, which is exactly these 13 questions.

**One sentiment differs (not fixed).** CM001577 "Hmm wer hat die Werbung gemacht? Musik ist super" is positive for
WEFRA and neutral for Gemini. It is half question, half praise. Over all comments that praise the video or its music,
Gemini says positive in 160 of 168 cases. We did not change the prompt for this one comment: tuning until the sample
is perfect would make the sample useless as a test.

**The keyword safety net adds false alarms (accepted).** In the tricky cases it flags "Bekomme Kopfschmerzen von
eurer Werbung" (a joke about the ad). In the real data it adds 32 comments to the AI's 147. We read all 32: they are
"hilft 20 Minuten, dann brennt es wieder" (the heartburn returns) and "was worried about feeling groggy but nothing
like that". On this data the net found nothing the AI had missed. We keep it, because the AI can fail differently on
the next delivery, and 32 extra comments to read cost less than one missed side effect.

## Limits

- 32 tricky cases and 20 labelled comments are a small test. Nobody has labelled all 3,464 comments, so a side effect
  that both the AI and the word list miss would not show up here.
- We wrote the tricky cases ourselves, so they only cover traps we thought of.
- An AI answer can vary between runs, even with temperature 0.
