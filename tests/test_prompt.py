import pandas as pd
import pytest

from pipeline.config import PROJECT_ROOT, ConfigError
from pipeline.prompt import load_prompt

REAL_PROMPT = PROJECT_ROOT / "prompts" / "classify_comments.md"


def test_real_prompt_loads_with_a_version():
    prompt = load_prompt(REAL_PROMPT)
    assert prompt.version.startswith("classify_comments@")
    assert len(prompt.version.split("@")[1]) == 12


def test_same_text_same_version_and_any_edit_changes_it(tmp_path):
    text = REAL_PROMPT.read_text(encoding="utf-8")
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text(text, encoding="utf-8")
    b.write_text(text + " ", encoding="utf-8")
    assert load_prompt(a).version.split("@")[1] == load_prompt(REAL_PROMPT).version.split("@")[1]
    assert load_prompt(a).version.split("@")[1] != load_prompt(b).version.split("@")[1]


def test_prompt_missing_a_label_is_rejected(tmp_path):
    text = REAL_PROMPT.read_text(encoding="utf-8").replace("`spam`", "spam")
    path = tmp_path / "p.md"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="does not define the labels: spam"):
        load_prompt(path)


def test_missing_prompt_file(tmp_path):
    with pytest.raises(ConfigError, match="missing"):
        load_prompt(tmp_path / "nope.md")


def test_examples_are_not_taken_from_the_labelled_sample():
    """Bonus A measures the AI against labelled_sample.csv; if those comments were
    in the prompt, the AI would have seen the answers and the score would mean nothing."""
    prompt = load_prompt(REAL_PROMPT).text.lower()
    sample = pd.read_csv(PROJECT_ROOT / "data" / "labelled_sample.csv", dtype=str, keep_default_na=False)
    leaked = [t for t in sample["comment_text"] if t.strip().lower() in prompt]
    assert leaked == []
