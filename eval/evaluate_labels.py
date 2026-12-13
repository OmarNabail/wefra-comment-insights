"""Bonus A, check the AI: python eval/evaluate_labels.py [--provider gemini|mock]

1. WEFRA's 20 labelled comments against the labels in our database (no AI call).
2. eval/adversarial_cases.csv: tricky comments we wrote, with the expected answer
   written down before any AI saw them (one AI request).
3. Real questions about special situations in the database: how many are flagged?

Writes eval/runs/<prompt version>.md, so different prompts can be compared.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402
from sqlalchemy import select  # noqa: E402

from pipeline import db  # noqa: E402
from pipeline.config import PROVIDERS, ConfigError, load_json_config, load_settings  # noqa: E402
from pipeline.llm import get_provider  # noqa: E402
from pipeline.llm.base import CommentInput, ProviderError  # noqa: E402
from pipeline.prompt import load_prompt  # noqa: E402
from pipeline.safety_net import apply_safety_net, failsafe, keyword_hits  # noqa: E402


def read_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    df["side_effect_flag"] = df["side_effect_flag"].str.lower() == "true"
    return df


def flag_numbers(expected: pd.Series, actual: pd.Series) -> dict:
    return {
        "found": int((expected & actual).sum()), "side_effects": int(expected.sum()),
        "false_alarms": int((~expected & actual).sum()), "harmless": int((~expected).sum()),
    }


def labelled_sample(engine) -> list[str]:
    c, cl = db.comments, db.classifications
    with engine.connect() as conn:
        ours = pd.read_sql(
            select(cl.c.comment_id, cl.c.topic, cl.c.sentiment, cl.c.side_effect_flag, cl.c.reason,
                   cl.c.model, cl.c.prompt_version)
            .select_from(cl.join(c, (c.c.comment_id == cl.c.comment_id) & (c.c.text_hash == cl.c.text_hash))), conn)
    both = read_csv(ROOT / "data" / "labelled_sample.csv").merge(ours, on="comment_id", how="left", suffixes=("", "_ai"))
    missing = int(both["topic_ai"].isna().sum())
    both = both.dropna(subset=["topic_ai"])
    lines = ["## WEFRA's labelled sample", ""]
    if both.empty:
        return lines + ["None of these comments is in the database yet. Run main.py first.", ""]
    lines += [f"Labels in the database come from {', '.join(sorted(set(both['model'])))} "
              f"with prompt {', '.join(sorted(set(both['prompt_version'])))}.", "",
              "| Field | Agreement |", "|---|---|"]
    for field in ("topic", "sentiment", "side_effect_flag"):
        lines.append(f"| {field} | {int((both[field] == both[field + '_ai']).sum())} of {len(both)} |")
    f = flag_numbers(both["side_effect_flag"], both["side_effect_flag_ai"].astype(bool))
    lines += ["", f"Side effects found: {f['found']} of {f['side_effects']}. "
                  f"False alarms: {f['false_alarms']} of {f['harmless']}."]
    if missing:
        lines.append(f"{missing} labelled comments are not classified yet and are left out.")
    for r in both.itertuples():
        wrong = [f"{n}: expected {a}, got {b}" for n, a, b in (
            ("topic", r.topic, r.topic_ai), ("sentiment", r.sentiment, r.sentiment_ai),
            ("flag", r.side_effect_flag, bool(r.side_effect_flag_ai))) if a != b]
        if wrong:
            lines.append(f"- {r.comment_id} \"{r.comment_text}\": {'; '.join(wrong)}. Reason given: {r.reason}")
    return lines + [""]


def tricky_cases(provider) -> list[str]:
    cases = read_csv(ROOT / "eval" / "adversarial_cases.csv")
    answers = {r.comment_id: r for r in provider.classify_batch(
        [CommentInput(r.id, r.comment_text, r.product) for r in cases.itertuples()])}
    ai_flag, final_flag, wrong = [], [], []
    for r in cases.itertuples():
        answer = answers.get(r.id)
        final = apply_safety_net(r.comment_text, answer) if answer else failsafe("no answer")
        ai = bool(answer and (answer.side_effect_flag or answer.topic == "side_effect"))
        ai_flag.append(ai)
        final_flag.append(final.side_effect_flag)
        if final.topic != r.topic:
            wrong.append(f"- {r.id} \"{r.comment_text}\" ({r.trap}): expected {r.topic}, got {final.topic} "
                         f"({final.flag_source}). {final.reason}")
    a = flag_numbers(cases["side_effect_flag"], pd.Series(ai_flag))
    n = flag_numbers(cases["side_effect_flag"], pd.Series(final_flag))
    return [
        "## Tricky cases we wrote", "",
        "| | Side effects found | False alarms |", "|---|---|---|",
        f"| AI alone | {a['found']} of {a['side_effects']} | {a['false_alarms']} of {a['harmless']} |",
        f"| AI + safety net | {n['found']} of {n['side_effects']} | {n['false_alarms']} of {n['harmless']} |",
        "", f"Topic correct: {len(cases) - len(wrong)} of {len(cases)}.", *wrong, "",
    ]


def special_questions(engine) -> list[str]:
    words = load_json_config("evaluation.json")["special_question_words"]
    c, cl = db.comments, db.classifications
    with engine.connect() as conn:
        rows = conn.execute(select(c.c.text_clean, cl.c.side_effect_flag)
                            .join(cl, c.c.comment_id == cl.c.comment_id).where(c.c.text_clean.is_not(None))).all()
    # Comments that also describe a symptom are rightly flagged: leave them out.
    questions = [flag for text, flag in rows
                 if any(w in text.lower() for w in words) and "?" in text and not keyword_hits(text)]
    return ["## Real questions about pregnancy, alcohol, other medicines or children", "",
            f"{sum(questions)} of {len(questions)} are flagged. All of them are only questions, so 0 is right.", ""]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Compare the AI's labels with known answers.")
    parser.add_argument("--provider", choices=PROVIDERS, help="override LLM_PROVIDER from .env")
    args = parser.parse_args()
    try:
        settings = load_settings(provider_override=args.provider)
        prompt = load_prompt(settings.prompt_file)
        provider = get_provider(settings, prompt)
    except ConfigError as err:
        print(f"Config error: {err}", file=sys.stderr)
        return 2
    engine = db.get_engine(settings.database_url)
    lines = [f"# Evaluation: {provider.model}, prompt {prompt.version}", ""]
    lines += labelled_sample(engine)
    try:
        lines += tricky_cases(provider)
    except ProviderError as err:
        print(f"AI error: {err}", file=sys.stderr)
        return 1
    lines += special_questions(engine)
    report = "\n".join(lines)
    print(report)
    path = ROOT / "eval" / "runs" / f"{provider.model}_{prompt.version.replace('@', '_')}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(report, encoding="utf-8", newline="\n")
    print(f"Saved to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
