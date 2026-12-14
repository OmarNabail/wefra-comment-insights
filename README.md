# Campaign Comment Insights

A re-runnable pipeline for the WEFRA LIFE case. It loads comment exports into PostgreSQL, cleans them, gets the most
reported side effects from openFDA, classifies every comment with an LLM and shows the results on a web page.

**Result for both deliveries:** 3,464 comments, 179 of them flagged as a possible side effect for human review.
The final labels are in [output/classified_comments.csv](output/classified_comments.csv).

![Report page](docs/report.png)

All three bonuses are included: [checking the AI](eval/results.md), a folder watcher, and Docker with PostgreSQL.

## Setup and run

### Everything in Docker (no setup, no API key)

```
docker compose up --build
```

Open http://localhost:8501. The database starts first, then both deliveries are processed, which takes about a minute.
Copy a new `delivery_*` folder into `data/` and it is processed by itself.

Without a key, a simple keyword mock replaces the LLM, and the report says so. Its labels are much worse than the real
ones, and the run overwrites `output/classified_comments.csv` (`git checkout output` brings the real results back).

### With the real LLM (Google Gemini, free tier)

1. Copy `.env.example` to `.env`.
2. Set `LLM_PROVIDER=gemini`, `GEMINI_API_KEY` (from Google AI Studio) and `GEMINI_MODEL=gemini-3.5-flash-lite`.
3. Run `docker compose up --build`. A first full run takes about 10 minutes and 30 requests.

If the database already has mock results, replace them once with
`docker compose run --rm pipeline python main.py data/delivery_2 --reclassify`.

### Python on your machine

Needs Python 3.10 and Docker for the database.

```
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
docker compose up -d db

python main.py data/delivery_1    # one command processes one delivery folder
python main.py data/delivery_2
streamlit run app/report.py       # http://localhost:8501
```

| Command | What it does |
|---|---|
| `python main.py <folder> --provider mock` | Run without an API key |
| `python main.py <folder> --reclassify` | Classify all comments again, for example after a prompt change |
| `python watch.py` | Process new delivery folders by itself |
| `python eval/evaluate_labels.py` | Compare the labels with the labelled sample (bonus A) |
| `python -m pytest` | Run the tests (needs the database) |
| `docker compose down -v` | Delete the database and start from zero |

## How it works

```mermaid
flowchart LR
    A[delivery folder<br/>4 CSV files] --> B[clean<br/>log every fix]
    B --> C[(PostgreSQL)]
    F[openFDA] --> C
    C -->|only new or<br/>changed texts| D[LLM]
    D --> E[safety net]
    E --> C
    C --> G[web report]
    C --> H[classified_comments.csv]
```

- **Running a delivery twice changes nothing.** Records are inserted or updated by their ID. One delivery is one
  transaction, so a failed load leaves no half-loaded data.
- **The LLM sees only new or changed comments.** A fingerprint of the cleaned text decides. Delivery 2 has 503 comments
  after cleaning: 434 new and 30 changed ones are classified, 39 unchanged ones are not. A second run makes 0 LLM calls.
- **Identical texts are sent once** per product, about 100 texts per request. The free tier stays far below its limits.
- **Settings are in `.env`**, word lists and rules in `config/`, the prompt in
  [prompts/classify_comments.md](prompts/classify_comments.md).

## Database

```mermaid
erDiagram
    products ||--o{ campaigns : has
    campaigns ||--o{ posts : has
    posts |o--o{ comments : "has (empty for orphans)"
    comments ||--o| classifications : "classified as"
    comments ||--o{ comment_revisions : "earlier versions"
    products ||--o{ fda_reactions : "ingredient reactions"
    deliveries ||--o{ comments : "first and last seen in"
    deliveries ||--o{ comment_revisions : "came with"
    deliveries ||--o{ data_issues : "cleaning log"

    products {
        string product_id PK
        string name
        string ingredient "cleaned, for openFDA"
    }
    campaigns {
        string campaign_id PK
        string product_id FK
        string product_ref "ID as written in the file"
        int budget_eur
    }
    posts {
        string post_id PK
        string campaign_id FK
        string campaign_ref
        string platform
        int impressions "NULL = unknown"
    }
    comments {
        string comment_id PK
        string post_id FK "NULL = post missing"
        string post_ref "ID as written in the file"
        text text_raw
        text text_clean
        string text_hash "has the text changed?"
        int first_delivery_id FK
        int last_delivery_id FK
    }
    classifications {
        string comment_id PK, FK
        string text_hash "which version was classified"
        string topic
        string sentiment
        bool side_effect_flag
        text reason
        string flag_source "llm, safety_net, failsafe, rule"
        string prompt_version
    }
    comment_revisions {
        int revision_id PK
        string comment_id FK
        text text_clean
        bool was_flagged
        int delivery_id FK
    }
    fda_reactions {
        string product_id PK, FK
        string term PK
        int count
        string query_url
    }
    deliveries {
        int delivery_id PK
        string name
        string checksum
    }
    data_issues {
        int issue_id PK
        int delivery_id FK
        string issue_type
        text raw_value
        text action
    }
```

The database enforces the main rule itself: a row with a side-effect flag and another topic, or the reverse, is rejected.

## Data cleaning

Two principles: a row is dropped only if it is an exact copy or has no usable ID, and every fix is logged with the old
value (table `data_issues`, `output/data_issues/*.csv`).

| Found | Count | What we did | Why |
|---|---|---|---|
| Exact duplicate rows | 87 | Kept one | Copies would count twice. Copies that differ only in spacing also count as the same. |
| Same comment ID twice with different text (CM000276) | 1 | The later edit counts, the older text is kept as history | The edit adds a side effect. A reviewer should see both versions. |
| Other date formats (ISO with Z, German, US, epoch seconds) | 600 | All stored as UTC | Day/month order was checked in the data: dates with `/` are month first, dates with `.` are day first. 10 digits are epoch seconds. |
| Times without a time zone | most | Read as German time | An assumption: the campaigns ran in Germany, but the data can't prove it. In the repeated hour when the clocks go back, the first one is used. |
| HTML codes (`&lt;3`) | 78 | Decoded | The LLM and the reviewer should see what the person wrote. |
| Spaces and line breaks around the text | 75 | Trimmed | Otherwise an unchanged text looks changed. |
| Empty text, `NULL`, `n/a` | 48 | Stored as "no text", not sent to the LLM | pandas would silently turn them into missing values, so files are read as plain text first. |
| Broken characters (`fÃ¼r`) | 4 | Repaired to `für` | UTF-8 was read with the wrong encoding somewhere before the export. |
| Platform names (`Insta`, `FB`, `YT`) | 5 | One name per platform | |
| German numbers (`25.000`) | 5 | 25000 | Read normally this becomes 25. |
| Missing impressions | 3 | Stored as unknown, not 0 | 0 would be a claim. |
| Product ID `P1` instead of `P01` | 1 | Corrected | Otherwise the campaign has no product. |
| Comments whose post does not exist | 29 | Kept, see below | |

If an older version of a comment arrives after a newer one, the newer one stays and the older one goes to the history.

### Some comments point to posts that do not exist. What did you do with them, and why?

We keep them. 29 comments point to a post that is in neither delivery.

- **Dropping them would break the side-effect rule.** Two of the 29 describe a side effect. A missing post is a problem
  of the export; the person's reaction still happened.
- **They are stored with an empty link** and the post ID from the file, and they are classified like all others.
- **We don't guess the product.** In the report they are a separate group, "Unknown (post missing)". Flagged ones are
  in the review list.
- **The link repairs itself.** Every run checks whether a missing post has arrived and then connects its comments.

The missing post IDs are in the issue log. In a real project we would ask the client for these posts.

## Never miss a side effect

The LLM is one part of a chain. The rules around it can only add a flag, never remove one:

1. **The prompt** says to flag when in doubt: hedged, about someone else, asked as a question, hidden in spam or an edit.
2. **Keyword safety net:** if the LLM says no but a German or English symptom word appears, the comment is flagged
   anyway. The reason shows the word and the LLM's own answer.
3. **No usable answer means flagged.** If the LLM fails on a comment, a human checks it, and the next run tries again.
4. **An edit can't remove a flag.** If an earlier version described a side effect, the comment stays flagged and the
   reason quotes the old text.

Of the 179 flags, 147 come from the LLM and 32 only from the safety net. We read these 32: all are false alarms, mostly
"hilft 20 Minuten, dann brennt es wieder" (the heartburn comes back). We keep the net as a second line of defence. On
the 19 hidden side effects in our own test cases, the LLM found all. Details and limits: [eval/results.md](eval/results.md).

The prompt also flags **special situations without a symptom**, such as use on a baby or an overdose, because drug
safety teams usually collect these too. The brief does not ask for this. A *question* about them is not flagged.

## openFDA: how to read the numbers

openFDA counts reports that **mention** the ingredient. People who report often take several medicines, and the API
can't restrict the count to the suspected one. That is why lupus appears for a skin cream. The numbers are background,
not proof of a cause.

We removed terms that are not a reaction of the body, such as "off label use" (list in `config/openfda.json`). For
hydrocortisone we count only reports with use on the skin. Each product in the report links to its openFDA query. If
openFDA is down, the pipeline continues with the earlier numbers.

## Privacy

On Gemini's free tier, Google may use the input to improve its products. That is fine for this fictional data. Real
comments about health need a paid tier or a local model. The author names are never sent to the LLM.

## Next steps with more time

- **Close the review loop:** let the expert confirm or dismiss a flag in the report, with name and date. Their decisions
  would also become a much larger labelled set.
- **Measure missed side effects properly:** have an expert label a random sample of unflagged comments.
- **Second opinion:** ask a second model and flag if either one says yes.
- **Alerts** when one symptom suddenly increases for a product.
- **Database migrations** (Alembic). Today a changed table structure means starting from zero.
- **Pin indirect dependencies too.** `requirements.txt` pins only the direct ones.

How AI tools were used, and what they got wrong: [AI_LOG.md](AI_LOG.md).
