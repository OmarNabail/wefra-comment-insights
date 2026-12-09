import pytest

from pipeline import config
from pipeline.config import ConfigError, load_json_config
from pipeline.labels import load_labels


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    return tmp_path


def test_missing_config_file_names_it(config_dir):
    with pytest.raises(ConfigError, match="config/labels.json is missing"):
        load_json_config("labels.json")


def test_invalid_json_names_the_file(config_dir):
    (config_dir / "labels.json").write_text('{"topics": [', encoding="utf-8")
    with pytest.raises(ConfigError, match="labels.json is not valid JSON"):
        load_json_config("labels.json")


def test_json_must_be_an_object(config_dir):
    (config_dir / "labels.json").write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ConfigError, match="must contain a JSON object"):
        load_json_config("labels.json")


@pytest.mark.parametrize(
    "content",
    ['{"sentiments": ["positive"]}', '{"topics": [], "sentiments": ["positive"]}', '{"topics": [""], "sentiments": ["x"]}'],
)
def test_labels_must_be_non_empty_lists(config_dir, content):
    (config_dir / "labels.json").write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match="non-empty list"):
        load_labels()
