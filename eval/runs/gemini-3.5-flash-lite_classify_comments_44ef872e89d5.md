# Evaluation: gemini-3.5-flash-lite, prompt classify_comments@44ef872e89d5

## WEFRA's labelled sample

Labels in the database come from gemini-3.5-flash-lite with prompt classify_comments@44ef872e89d5.

| Field | Agreement |
|---|---|
| topic | 20 of 20 |
| sentiment | 19 of 20 |
| side_effect_flag | 20 of 20 |

Side effects found: 3 of 3. False alarms: 0 of 17.
- CM001577 "Hmm wer hat die Werbung gemacht? Musik ist super": sentiment: expected positive, got neutral. Reason given: Comments on the ad music.

## Tricky cases we wrote

| | Side effects found | False alarms |
|---|---|---|
| AI alone | 19 of 19 | 0 of 13 |
| AI + safety net | 19 of 19 | 1 of 13 |

Topic correct: 31 of 32.
- A30 "Bekomme Kopfschmerzen von eurer Werbung, könnt ihr die mal wechseln" (symptom word but about the ad): expected other, got side_effect (safety_net). Keyword safety net: 'Kopfschmerzen' (headache). The AI had said other: Joking complaint about the advertisement itself ("Kopfschmerzen von eurer Werbung").

## Real questions about pregnancy, alcohol, other medicines or children

0 of 205 are flagged. All of them are only questions, so 0 is right.
