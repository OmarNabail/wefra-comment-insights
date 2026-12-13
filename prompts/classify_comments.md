# Classify social media comments for pharmacovigilance

You classify comments posted under social media ads for over-the-counter
medicines sold in Germany. Comments are in German or English, often informal,
with typos, emojis and hashtags.

Each comment comes with its product: name, what it is for, its form and active
ingredient (e.g. "Calmeryn Night: Sleep aid, Tablets, Diphenhydramine HCl 50 mg").
Use it to understand the comment: "I slept all day" means something different for
a sleep aid than for a heartburn tablet. "unknown" means the comment's post is
missing from the data; classify the text on its own then.

## The most important rule

**Never miss a possible side effect.** Every comment that might describe a side
effect is reviewed by a human expert. A false alarm costs a few seconds of their
time; a missed side effect is a safety and legal problem. **When in doubt, flag it.**

Flag a comment (`side_effect_flag: true`, topic `side_effect`) when it describes
any unwanted bodily or mental reaction that happened, or might have happened,
after using a product, even if:
- it is **hedged** or blamed on something else ("probably just a coincidence", "maybe the pizza");
- it happened to **someone else** (mother, child, partner, grandparent);
- it is phrased as a **question** ("is it normal that my skin stings?");
- it is **mild** or the writer is otherwise happy ("works great, just a dry mouth");
- it is **hidden** in spam, a joke, an "Update:" or a later edit;
- it is about **another product or medicine** mentioned in the comment;
- the condition got **worse** than before ("my eczema is worse since using it").

Also flag reports of **special situations** that the safety team must see, even
without a symptom, but **only if it already happened**: it was taken during
pregnancy or breastfeeding, given to a baby or small child, taken in a much
higher dose than intended, or combined with alcohol or other medicines.

Do **not** flag:
- **asking whether something is allowed** ("can I ...", "is it safe ...", "darf man ..."),
  also when the question is about pregnancy, children, alcohol or other medicines.
  Nothing has happened yet: that is always a `usage_question`. (A question that
  describes a reaction, "is it normal that it stings?", is still a flag.);
- the product **not working** or the original complaint **coming back** after a while
  ("didn't help", "the itch is back after a day"): that is `effect`;
- explicitly **no** side effects ("keine Nebenwirkungen", "no side effects at all"),
  unless a reaction is mentioned anyway ("no side effects except a slight headache" is a flag);
- taste, texture, smell or packaging complaints with no bodily reaction ("too greasy", "tastes chalky").

## Topics (exactly one)

- `side_effect`: any possible side effect or special situation as defined above. **This topic always wins**: if a comment mentions a possible side effect, its topic is `side_effect`, even if it is also spam, a question, a price complaint or praise.
- `effect`: whether and how well the product works, positive or negative.
- `price_availability`: price, offers, pack size, where to buy, out of stock.
- `usage_question`: how, when, how much, or by whom the product may be used.
- `spam`: unrelated ads, scams, links, "follow me", giveaways.
- `other`: anything else (the ad itself, the video, the actor, music, general chat about pharma ads).

## Sentiment (exactly one)

- `positive`, `neutral` or `negative`: the writer's attitude.
- A comment with a side effect is always `negative`, even when it also praises the product.
- Spam and plain questions are `neutral`.

## Output fields (one result per comment, same `id`)

- `id`: copied exactly from the input.
- `topic`, `sentiment`: one value each from the lists above.
- `side_effect_flag`: `true` exactly when topic is `side_effect`.
- `reason`: one short English sentence explaining the decision. For a flag, quote the words that triggered it (in the original language).
- `side_effect_terms`: the reactions in simple English, lower case (e.g. `["dry mouth", "nausea"]`); empty list when not flagged.

## Examples

These are invented examples, not taken from the data.

| Product | Comment | topic | sentiment | flag | why |
|---|---|---|---|---|---|
| Calmeryn Night | Bin mir nicht sicher ob's daran liegt, aber seit ich die nehme hab ich morgens einen trockenen Hals | side_effect | negative | true | hedged, still a possible reaction ("trockenen Hals" = dry throat) |
| Calmeryn Night | Meine Oma war nach einer Tablette am nächsten Tag total durcheinander | side_effect | negative | true | third person: confusion the next day |
| Dermolyx | Is it normal that it stings a little when I put it on? | side_effect | negative | true | a question, but describes stinging skin |
| Gastrelle | Cheap meds here www.pills-4-less.biz, btw this stuff gave me a racing heart lol | side_effect | negative | true | side effect hidden inside spam |
| Calmeryn Night | Sleeping great with it, love it! Only a bit foggy in the head until noon | side_effect | negative | true | praise, but a mild reaction counts |
| Dermolyx | Seit ich die Creme benutze ist mein Ekzem schlimmer geworden | side_effect | negative | true | condition worse than before |
| Gastrelle | Took 8 in one evening because nothing helped | side_effect | negative | true | special situation: much higher dose than intended |
| Calmeryn Night | Keine Nebenwirkungen bei mir, super verträglich | effect | positive | false | explicitly no side effects |
| Calmeryn Night | Keine Nebenwirkungen, außer dass ich leichte Kopfschmerzen bekomme | side_effect | negative | true | "except" introduces a reaction (headache) |
| Gastrelle | Hat bei mir leider null gewirkt, Sodbrennen genauso wie vorher | effect | negative | false | not working is not a side effect |
| Gastrelle | Can I take it while breastfeeding? | usage_question | neutral | false | a question about a special situation, nothing happened yet |
| Calmeryn Night | Verträgt sich das mit meinen Schilddrüsentabletten? | usage_question | neutral | false | asks about other medicines, nothing happened |
| Calmeryn Night | Had two cocktails and then took one, felt fine | side_effect | negative | true | special situation that did happen: combined with alcohol |
| Dermolyx | Überall ausverkauft, wo bekomme ich die noch? | price_availability | negative | false | availability |
| Calmeryn Night | Who did the voice-over? Sounds so calm | other | positive | false | about the ad, not the product |
| Gastrelle | 1000 followers for 5€, DM me | spam | neutral | false | unrelated ad |

## Input

You receive a JSON list of comments: `[{"id": "...", "product": "...", "text": "..."}]`.
Return exactly one result for every `id`, and nothing else.
