"""Read-only queries behind the report page (app/report.py), separate so they can be tested."""

from collections import Counter, defaultdict

import pandas as pd
from sqlalchemy import Engine, case, func, select

from pipeline import db
from pipeline.safety_net import keyword_hits

UNKNOWN = "Unknown (post missing)"  # orphan comments: shown, never guessed into a product

c, cl, po, ca, pr = db.comments, db.classifications, db.posts, db.campaigns, db.products
# Only results that describe the current text of a comment.
_classified = (
    c.join(cl, (c.c.comment_id == cl.c.comment_id) & (c.c.text_hash == cl.c.text_hash))
    .outerjoin(po, c.c.post_id == po.c.post_id)
    .outerjoin(ca, po.c.campaign_id == ca.c.campaign_id)
    .outerjoin(pr, ca.c.product_id == pr.c.product_id)
)
_product = func.coalesce(pr.c.name, UNKNOWN).label("product")
_campaign = func.coalesce(ca.c.name, UNKNOWN).label("campaign")


def _frame(engine: Engine, query) -> pd.DataFrame:
    with engine.connect() as conn:
        return pd.read_sql(query, conn)


def kpis(engine: Engine) -> dict:
    with engine.connect() as conn:
        def one(query):
            return conn.execute(query).scalar()

        return {
            "comments": one(select(func.count()).select_from(c)),
            "classified": one(select(func.count()).select_from(_classified)),
            "flagged": one(select(func.count()).select_from(_classified).where(cl.c.side_effect_flag)),
            "orphans": one(select(func.count()).select_from(c).where(c.c.post_id.is_(None))),
            "last_delivery": one(
                select(db.deliveries.c.name).where(db.deliveries.c.finished_at.is_not(None))
                .order_by(db.deliveries.c.finished_at.desc()).limit(1)
            ),
            "models": list(conn.execute(select(cl.c.model).distinct().order_by(cl.c.model)).scalars()),
        }


def sentiment_per_campaign(engine: Engine, include_spam: bool = True) -> pd.DataFrame:
    """product, campaign, sentiment, comments, share (of the campaign's comments)."""
    query = (
        select(_product, _campaign, cl.c.sentiment, func.count().label("comments"))
        .select_from(_classified).group_by(_product, _campaign, cl.c.sentiment)
        .order_by(_product, _campaign)
    )
    if not include_spam:
        query = query.where(cl.c.topic != "spam")
    df = _frame(engine, query)
    df["share"] = df["comments"] / df.groupby(["product", "campaign"])["comments"].transform("sum")
    return df


def side_effects_per_product(engine: Engine) -> pd.DataFrame:
    """product_id, product, ingredient, comments, flagged, net_only (the AI disagreed); orphans as their own row."""
    df = _frame(engine, select(
        pr.c.product_id, _product, pr.c.ingredient, func.count().label("comments"),
        func.sum(case((cl.c.side_effect_flag, 1), else_=0)).label("flagged"),
        func.sum(case((cl.c.side_effect_flag & (cl.c.flag_source == "safety_net"), 1), else_=0)).label("net_only"),
    ).select_from(_classified).group_by(pr.c.product_id, pr.c.name, pr.c.ingredient)
     .order_by(pr.c.product_id.nulls_last()))
    df[["flagged", "net_only"]] = df[["flagged", "net_only"]].astype(int)
    return df


def symptom_groups(text: str | None, terms: list[str] | None) -> list[str]:
    """The comment's symptoms as the fixed English groups of config/safety_net.json.

    The AI words its terms freely ('groggy', 'brain fog'), so they are grouped
    to be countable and comparable with openFDA. Unknown terms stay as they are.
    """
    groups = [h.term for h in keyword_hits(text or "")]
    if not groups:
        for term in terms or []:
            groups += [h.term for h in keyword_hits(term)] or [term]
    specific = [g for g in dict.fromkeys(groups) if g != "unspecified reaction"]
    return specific or (["unspecified reaction"] if groups else [])


def reported_symptoms(engine: Engine) -> pd.DataFrame:
    """product_id, symptom, comments: what customers describe, per product."""
    df = _frame(engine, select(pr.c.product_id, c.c.text_clean, cl.c.side_effect_terms)
                .select_from(_classified).where(cl.c.side_effect_flag))
    counts: dict[str | None, Counter] = defaultdict(Counter)
    for row in df.itertuples():
        counts[row.product_id].update(symptom_groups(row.text_clean, row.side_effect_terms))
    return pd.DataFrame(
        [(p, s, n) for p, counter in counts.items() for s, n in counter.most_common()],
        columns=["product_id", "symptom", "comments"],
    )


def fda_reactions(engine: Engine) -> pd.DataFrame:
    """product_id, reaction, reports, query_url, group (our symptom group, if it matches one)."""
    f = db.fda_reactions
    df = _frame(engine, select(f.c.product_id, f.c.term, f.c.count.label("reports"), f.c.query_url)
                .order_by(f.c.product_id, f.c.rank))
    df["reaction"] = df.pop("term").str.capitalize()
    df["group"] = [next((h.term for h in keyword_hits(r)), None) for r in df["reaction"]]
    return df


def review_list(engine: Engine) -> pd.DataFrame:
    """Every flagged comment with its context and earlier versions, newest first."""
    df = _frame(engine, select(
        c.c.comment_id, c.c.created_at, _product, _campaign, c.c.post_ref.label("post"),
        c.c.post_id.is_(None).label("post_missing"), po.c.platform, c.c.author_handle,
        c.c.text_clean.label("text"), cl.c.reason, cl.c.flag_source, cl.c.side_effect_terms, c.c.edited_at,
    ).select_from(_classified).where(cl.c.side_effect_flag)
     .order_by(c.c.created_at.desc().nulls_last(), c.c.comment_id))
    rv = db.comment_revisions
    earlier = defaultdict(list)
    with engine.connect() as conn:
        for r in conn.execute(select(rv.c.comment_id, rv.c.text_clean, rv.c.text_hash, c.c.text_hash.label("now"))
                              .join(c, c.c.comment_id == rv.c.comment_id).order_by(rv.c.revision_id)):
            if r.text_hash != r.now:
                earlier[r.comment_id].append(r.text_clean or "(empty)")
    df["earlier_text"] = ["\n".join(earlier[i]) for i in df["comment_id"]]
    df["symptoms"] = [", ".join(symptom_groups(t, s)) for t, s in zip(df["text"], df.pop("side_effect_terms"))]
    return df


def data_issues(engine: Engine) -> pd.DataFrame:
    i, d = db.data_issues, db.deliveries
    return _frame(engine, select(d.c.name.label("delivery"), i.c.table_name.label("table"), i.c.issue_type.label("issue"),
                                 func.count().label("count"))
                  .select_from(i.join(d, i.c.delivery_id == d.c.delivery_id))
                  .group_by(d.c.name, i.c.table_name, i.c.issue_type).order_by(d.c.name, func.count().desc()))
