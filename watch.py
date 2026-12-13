"""Run the pipeline by itself when a new delivery folder appears: python watch.py

Checks WATCH_DIR every WATCH_INTERVAL_SECONDS for delivery_* folders. A folder is
processed once its files have stopped changing (the copy is complete) and:
- it was never loaded, or its files changed since (checksum in the deliveries table), or
- some comments still have no AI result (daily quota used up, failed batch).
A broken folder is reported once and tried again when its files change; a temporary
problem (database down, quota) is tried again after WATCH_RETRY_MINUTES.
"""

import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine, func, or_, select
from sqlalchemy.exc import SQLAlchemyError

import main as pipeline_main
from pipeline import db
from pipeline.config import ConfigError, load_settings, load_watch_settings
from pipeline.ingest import DeliveryError, read_delivery


def delivery_folders(folder: Path) -> list[Path]:
    """delivery_* folders in number order, so delivery_10 comes after delivery_9."""
    def key(p: Path):
        return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", p.name)]

    return sorted((p for p in folder.glob("delivery_*") if p.is_dir()), key=key)


def snapshot(folder: Path) -> tuple:
    """Names, sizes and change times of the files: equal twice in a row = copy finished."""
    files = []
    for f in sorted(folder.iterdir()):
        if f.is_file():
            info = f.stat()
            files.append((f.name, info.st_size, info.st_mtime_ns))
    return tuple(files)


def is_done(engine: Engine, folder: Path) -> bool:
    d, c, cl = db.deliveries, db.comments, db.classifications
    try:
        checksum = read_delivery(folder).checksum
    except DeliveryError:
        return False  # the pipeline run reports what is wrong
    try:
        with engine.connect() as conn:
            loaded = conn.execute(select(d.c.delivery_id).where(
                d.c.name == folder.name, d.c.checksum == checksum, d.c.finished_at.is_not(None))).first()
            if loaded is None:
                return False
            unclassified = conn.execute(
                select(func.count()).select_from(c.outerjoin(cl, c.c.comment_id == cl.c.comment_id))
                .where(or_(cl.c.comment_id.is_(None), cl.c.text_hash != c.c.text_hash,
                           cl.c.flag_source == "failsafe"))
            ).scalar_one()
        return unclassified == 0
    except SQLAlchemyError:
        return False  # no tables yet, or the database is down: the run decides


class Watcher:
    def __init__(self, engine: Engine, folder: Path, retry_seconds: float,
                 run: Callable[[Path], int], clock: Callable[[], float] = time.monotonic) -> None:
        self.engine, self.folder, self.retry_seconds = engine, folder, retry_seconds
        self.run, self.clock = run, clock
        self.seen: dict[str, tuple] = {}  # last snapshot per folder
        self.handled: dict[str, tuple] = {}  # snapshot that is done or broken: wait for a change
        self.retry_at: dict[str, float] = {}

    def check(self) -> None:
        """One round over all folders."""
        for path in delivery_folders(self.folder):
            name, now = path.name, snapshot(path)
            finished_copying = bool(now) and self.seen.get(name) == now
            self.seen[name] = now
            if not finished_copying or self.handled.get(name) == now:
                continue
            if self.clock() < self.retry_at.get(name, 0):
                continue
            if is_done(self.engine, path):
                print(f"{name}: already processed, skipped")
                self.handled[name] = now
                continue
            print(f"{name}: new or unfinished, starting the pipeline")
            code = self.run(path)
            if code == pipeline_main.EXIT_OK:
                print(f"{name}: done")
                self.handled[name] = now
            elif code == pipeline_main.EXIT_BAD_INPUT:
                print(f"{name}: can't be processed, waiting until its files change")
                self.handled[name] = now
            else:
                print(f"{name}: not finished, trying again in {self.retry_seconds / 60:g} minutes")
                self.retry_at[name] = self.clock() + self.retry_seconds


def main() -> int:
    sys.stdout.reconfigure(line_buffering=True, errors="replace")
    try:
        settings, watch = load_settings(), load_watch_settings()
    except ConfigError as err:
        print(f"Config error: {err}", file=sys.stderr)
        return 2
    watcher = Watcher(db.get_engine(settings.database_url), watch.folder, watch.retry_minutes * 60,
                      run=lambda path: pipeline_main.main([str(path)]))
    print(f"Watching {watch.folder} every {watch.interval_seconds} seconds. Stop with Ctrl+C.")
    try:
        while True:
            watcher.check()
            time.sleep(watch.interval_seconds)
    except KeyboardInterrupt:
        print("Stopped.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
