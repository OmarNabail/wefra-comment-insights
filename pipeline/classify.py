"""Classify comments: pick the ones that need it, ask the AI, apply the safety net, save.

- Only comments without a result for their CURRENT text are sent: new comments,
  edited comments, and earlier fail-safe results (those were never really
  classified). A re-run therefore makes 0 AI calls. --reclassify sends all.
- Identical texts under the same product are sent once (46 copies of one spam
  text cost one slot in a batch); every copy gets the same answer.
- Answers missing from a batch are asked for again together in one extra
  request; still missing -> fail-safe flag (a human checks it).
- Daily quota used up -> stop cleanly; the rest stays unclassified and is picked
  up by the next run.
- Once flagged, stays flagged (decision #7): if an earlier version of a comment
  was flagged, or contains a symptom word, an edit can't remove the flag. The
  reason quotes the earlier text. Only a human clears it.
- Results are saved after every batch, so a crash or quota stop loses nothing.
"""

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import Engine, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from pipeline import db
from pipeline.llm.base import (
    CommentInput,
    LLMProvider,
    LLMResult,
    ProviderError,
    ProviderSetupError,
    QuotaExhausted,
)
from pipeline.safety_net import Decision, apply_safety_net, empty_comment, failsafe, keyword_hits

QUOTE_LENGTH = 200  # characters of an earlier text quoted in a reason


@dataclass
class ClassifyResult:
    pending: int = 0  # comments that needed a result
    empty: int = 0  # of those, empty text (no AI call)
    texts_sent: int = 0  # distinct (text, product) pairs sent to the AI
    ai_requests: int = 0  # batches sent (retries inside the provider not counted)
    retries: list[str] = field(default_factory=list)  # provider retries and their reasons
    saved: int = 0
    by_source: Counter = field(default_factory=Counter)  # flagged comments per flag_source
    stopped_for_quota: bool = False
    left_for_next_run: int = 0


@dataclass
class _Pending:
    comment_id: str
    text: str | None
    text_hash: str
    product: str | None
    earlier: str | None = None  # why an earlier version keeps the flag (quoted text)


def _product_label(row) -> str | None:
    """'Calmeryn Night: Sleep aid, Tablets, Diphenhydramine HCl 50 mg', or None if unknown."""
    if row.product_name is None:
        return None
    details = ", ".join(v for v in (row.category, row.form, row.active_ingredient_raw) if v)
    return f"{row.product_name}: {details}" if details else row.product_name


def _quote(text: str) -> str:
    return text if len(text) <= QUOTE_LENGTH else text[:QUOTE_LENGTH] + "…"


def _remember_verdicts(conn) -> None:
    """Copy each verdict to the matching old text in the history, before it is overwritten.

    Only verdicts on the text itself count: 'rule' is inherited from an even older
    text, and 'failsafe' means there was no verdict.
    """
    rv, cl = db.comment_revisions, db.classifications
    conn.execute(
        update(rv).values(was_flagged=cl.c.side_effect_flag)
        .where(rv.c.comment_id == cl.c.comment_id, rv.c.text_hash == cl.c.text_hash,
               cl.c.flag_source.in_(("llm", "safety_net")), rv.c.was_flagged != cl.c.side_effect_flag)
    )


def _load_pending(conn, reclassify: bool) -> list[_Pending]:
    c, cl, po, ca, pr = db.comments, db.classifications, db.posts, db.campaigns, db.products
    query = (
        select(
            c.c.comment_id, c.c.text_clean, c.c.text_hash,
            pr.c.name.label("product_name"), pr.c.category, pr.c.form, pr.c.active_ingredient_raw,
        )
        .select_from(
            c.outerjoin(po, c.c.post_id == po.c.post_id)
            .outerjoin(ca, po.c.campaign_id == ca.c.campaign_id)
            .outerjoin(pr, ca.c.product_id == pr.c.product_id)
            .outerjoin(cl, c.c.comment_id == cl.c.comment_id)
        )
        .order_by(c.c.comment_id)
    )
    if not reclassify:
        query = query.where(or_(
            cl.c.comment_id.is_(None),          # never classified
            cl.c.text_hash != c.c.text_hash,    # text changed since
            cl.c.flag_source == "failsafe",     # earlier attempt failed
        ))
    rows = conn.execute(query).all()
    if not rows:
        return []

    # Earlier versions of these comments (comment_revisions), for "once flagged, stays flagged".
    rv = db.comment_revisions
    revisions = defaultdict(list)
    for r in conn.execute(
        select(rv.c.comment_id, rv.c.text_clean, rv.c.text_hash, rv.c.edited_at, rv.c.was_flagged)
        .where(rv.c.comment_id.in_([r.comment_id for r in rows]))
        .order_by(rv.c.revision_id)
    ):
        revisions[r.comment_id].append(r)

    pending = []
    for r in rows:
        p = _Pending(r.comment_id, r.text_clean, r.text_hash, _product_label(r))
        earlier = [v for v in revisions[r.comment_id] if v.text_hash != r.text_hash and v.text_clean]
        flagged = next((v for v in earlier if v.was_flagged), None)
        if flagged:
            p.earlier = f"an earlier version was flagged: '{_quote(flagged.text_clean)}'" + (
                f" (edited {flagged.edited_at:%Y-%m-%d})" if flagged.edited_at else "")
        else:
            with_symptom = next((v for v in earlier if keyword_hits(v.text_clean)), None)
            if with_symptom:
                words = ", ".join(f"'{h.word}'" for h in keyword_hits(with_symptom.text_clean))
                p.earlier = f"an earlier version mentions {words}: '{_quote(with_symptom.text_clean)}'"
        pending.append(p)
    return pending


def _keep_earlier_flag(decision: Decision, earlier: str | None) -> Decision:
    """Decision #7: an edit never removes a flag."""
    if earlier is None or decision.flag_source == "failsafe":
        return decision
    if decision.side_effect_flag:
        return Decision(decision.topic, decision.sentiment, True,
                        f"{decision.reason} (Also, {earlier}.)", decision.flag_source,
                        decision.side_effect_terms)
    return Decision(
        "side_effect", "negative", True,
        f"Flagged because {earlier}. The current text alone was classified as "
        f"{decision.topic}: {decision.reason}",
        "rule", decision.side_effect_terms,
    )


def _save(conn, decisions: dict[str, tuple[_Pending, Decision]], model: str, prompt_version: str) -> None:
    if not decisions:
        return
    rows = [
        dict(comment_id=p.comment_id, text_hash=p.text_hash, topic=d.topic, sentiment=d.sentiment,
             side_effect_flag=d.side_effect_flag, reason=d.reason, flag_source=d.flag_source,
             side_effect_terms=d.side_effect_terms, model=model, prompt_version=prompt_version)
        for p, d in decisions.values()
    ]
    stmt = pg_insert(db.classifications).values(rows)
    update_cols = {k: stmt.excluded[k] for k in rows[0] if k != "comment_id"}
    update_cols["classified_at"] = stmt.excluded.classified_at
    conn.execute(stmt.on_conflict_do_update(index_elements=["comment_id"], set_=update_cols))


def _ask(provider: LLMProvider, items: list[CommentInput], result: ClassifyResult) -> tuple[dict[str, LLMResult], str | None]:
    """One batch, plus one extra request for answers that came back missing.
    Returns the answers by id and, if the AI failed, why."""
    answers: dict[str, LLMResult] = {}
    todo = items
    for _attempt in range(2):
        result.ai_requests += 1
        try:
            for r in provider.classify_batch(todo):
                answers[r.comment_id] = r
        except (QuotaExhausted, ProviderSetupError):
            raise  # stop the run: retrying or fail-safing every comment would not help
        except ProviderError as err:
            return answers, str(err)
        todo = [i for i in todo if i.comment_id not in answers]
        if not todo:
            break
    return answers, ("the AI returned no answer for this comment" if todo else None)


def classify_comments(
    engine: Engine,
    provider: LLMProvider,
    prompt_version: str,
    batch_size: int,
    reclassify: bool = False,
    progress: Callable[[str], None] | None = None,
) -> ClassifyResult:
    result = ClassifyResult()
    say = progress or (lambda msg: None)
    with engine.begin() as conn:
        _remember_verdicts(conn)
        pending = _load_pending(conn, reclassify)
    result.pending = len(pending)

    # Empty comments: decided without the AI.
    empty = {p.comment_id: (p, _keep_earlier_flag(empty_comment(), p.earlier)) for p in pending if not p.text}
    result.empty = len(empty)
    result.by_source.update(d.flag_source for _, d in empty.values() if d.side_effect_flag)
    with engine.begin() as conn:
        _save(conn, empty, provider.model, prompt_version)
    result.saved += len(empty)

    # Identical text + same product: ask once, answer all copies.
    groups: dict[tuple[str, str | None], list[_Pending]] = defaultdict(list)
    for p in pending:
        if p.text:
            groups[(p.text_hash, p.product)].append(p)
    group_list = list(groups.values())
    result.texts_sent = len(group_list)
    batches = [group_list[i:i + batch_size] for i in range(0, len(group_list), batch_size)]

    for n, batch in enumerate(batches, start=1):
        items = [CommentInput(g[0].comment_id, g[0].text, g[0].product) for g in batch]
        try:
            answers, failure = _ask(provider, items, result)
        except QuotaExhausted as err:
            result.stopped_for_quota = True
            result.left_for_next_run = sum(len(g) for b in batches[n - 1:] for g in b)
            say(f"  stopped: {err}")
            break

        decisions = {}
        for group in batch:
            answer = answers.get(group[0].comment_id)
            for p in group:
                d = apply_safety_net(p.text, answer) if answer else failsafe(failure or "no answer")
                d = _keep_earlier_flag(d, p.earlier)
                decisions[p.comment_id] = (p, d)
        with engine.begin() as conn:
            _save(conn, decisions, provider.model, prompt_version)
        result.saved += len(decisions)
        result.by_source.update(d.flag_source for _, d in decisions.values() if d.side_effect_flag)
        flagged = sum(d.side_effect_flag for _, d in decisions.values())
        say(f"  batch {n}/{len(batches)}: {len(decisions)} comments, {flagged} flagged"
            + (f" (AI failed: {failure})" if failure else ""))

    result.retries = list(getattr(provider, "retries", []))
    return result


def flag_counts(engine: Engine) -> Counter:
    """Flagged comments in the whole database, per flag_source."""
    cl = db.classifications
    with engine.connect() as conn:
        return Counter(dict(conn.execute(
            select(cl.c.flag_source, func.count()).where(cl.c.side_effect_flag).group_by(cl.c.flag_source)
        ).all()))
