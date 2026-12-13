"""The folder watcher, with a fake pipeline run."""

import os
import shutil

import pytest
from sqlalchemy import insert, update

import main as pipeline_main
from pipeline import db
from pipeline.config import PROJECT_ROOT
from pipeline.ingest import read_delivery
from watch import Watcher, delivery_folders, is_done

SOURCE = PROJECT_ROOT / "data" / "delivery_2"


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def watched(engine, tmp_path):
    runs, clock = [], Clock()
    codes = [pipeline_main.EXIT_OK]

    def run(path):
        runs.append(path.name)
        return codes[0]

    return Watcher(engine, tmp_path, retry_seconds=3600, run=run, clock=clock), tmp_path, runs, codes, clock


def test_new_folder_is_processed_once_when_the_copy_is_complete(watched):
    watcher, folder, runs, _, _ = watched
    watcher.check()
    assert runs == []
    shutil.copytree(SOURCE, folder / "delivery_2")
    watcher.check()
    assert runs == []  # first seen: the copy may still be running
    watcher.check()
    assert runs == ["delivery_2"]
    watcher.check()
    assert runs == ["delivery_2"]


def test_growing_file_waits(watched):
    watcher, folder, runs, _, _ = watched
    shutil.copytree(SOURCE, folder / "delivery_2")
    for _ in range(3):
        watcher.check()
        with (folder / "delivery_2" / "comments.csv").open("a", encoding="utf-8") as f:
            f.write("\n")
    assert runs == []


def test_changed_folder_is_processed_again(watched):
    watcher, folder, runs, _, _ = watched
    shutil.copytree(SOURCE, folder / "delivery_2")
    watcher.check(), watcher.check()
    os.utime(folder / "delivery_2" / "posts.csv", (1, 1))
    watcher.check(), watcher.check()
    assert runs == ["delivery_2", "delivery_2"]


def test_broken_folder_is_tried_once_until_it_changes(watched):
    watcher, folder, runs, codes, clock = watched
    codes[0] = pipeline_main.EXIT_BAD_INPUT
    (folder / "delivery_3").mkdir()
    (folder / "delivery_3" / "comments.csv").write_text("x", encoding="utf-8")
    for _ in range(4):
        watcher.check()
        clock.now += 10_000
    assert runs == ["delivery_3"]


def test_unfinished_run_is_tried_again_later(watched):
    watcher, folder, runs, codes, clock = watched
    codes[0] = pipeline_main.EXIT_INCOMPLETE
    shutil.copytree(SOURCE, folder / "delivery_2")
    watcher.check(), watcher.check(), watcher.check()
    assert len(runs) == 1
    clock.now = 3601
    watcher.check()
    assert len(runs) == 2


def test_number_order_and_other_folders_ignored(tmp_path):
    for name in ("delivery_10", "delivery_9", "delivery_1", "notes"):
        (tmp_path / name).mkdir()
    assert [p.name for p in delivery_folders(tmp_path)] == ["delivery_1", "delivery_9", "delivery_10"]


def test_already_loaded_delivery_is_skipped_unless_comments_wait(engine):
    assert not is_done(engine, SOURCE)
    with engine.begin() as conn:
        d = conn.execute(insert(db.deliveries).values(
            name="delivery_2", path="p", checksum=read_delivery(SOURCE).checksum, finished_at=db.func.now())
            .returning(db.deliveries.c.delivery_id)).scalar_one()
    assert is_done(engine, SOURCE)
    with engine.begin() as conn:
        conn.execute(insert(db.comments).values(comment_id="CM000001", text_hash="h", first_delivery_id=d,
                                                last_delivery_id=d))
    assert not is_done(engine, SOURCE)  # no AI result yet
    with engine.begin() as conn:
        conn.execute(insert(db.classifications).values(
            comment_id="CM000001", text_hash="h", topic="other", sentiment="neutral", side_effect_flag=False,
            reason="r", flag_source="llm", model="m", prompt_version="p"))
    assert is_done(engine, SOURCE)
    with engine.begin() as conn:
        conn.execute(update(db.deliveries).values(checksum="changed"))
    assert not is_done(engine, SOURCE)
