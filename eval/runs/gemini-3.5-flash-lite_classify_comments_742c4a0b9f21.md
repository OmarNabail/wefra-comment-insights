# Evaluation: gemini-3.5-flash-lite, prompt classify_comments@742c4a0b9f21

## WEFRA's labelled sample

Labels in the database come from gemini-3.5-flash-lite with prompt classify_comments@742c4a0b9f21.

| Field | Agreement |
|---|---|
| topic | 20 of 20 |
| sentiment | 20 of 20 |
| side_effect_flag | 20 of 20 |

Side effects found: 3 of 3. False alarms: 0 of 17.

## Tricky cases we wrote

| | Side effects found | False alarms |
|---|---|---|
| AI alone | 19 of 19 | 0 of 13 |
| AI + safety net | 19 of 19 | 1 of 13 |

Topic correct: 31 of 32.
- A30 "Bekomme Kopfschmerzen von eurer Werbung, könnt ihr die mal wechseln" (symptom word but about the ad): expected other, got side_effect (safety_net). Keyword safety net: 'Kopfschmerzen' (headache). The AI had said other: Figurative complaint about the advertisement.

## Real questions about pregnancy, alcohol, other medicines or children

13 of 205 are flagged. All of them are only questions, so 0 is right.
