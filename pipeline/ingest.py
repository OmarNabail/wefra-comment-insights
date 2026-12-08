"""Read a delivery folder exactly as delivered: every value stays a string.

Nothing is converted or guessed here (no "P01" -> number, no "NULL" -> empty).
Cleaning happens later, in clean.py, where every change can be logged.
The expected files and columns are described in config/delivery_format.json.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from pipeline.config import PROJECT_ROOT

FORMAT_FILE = PROJECT_ROOT / "config" / "delivery_format.json"


class DeliveryError(Exception):
    """The folder cannot be read as a delivery."""


@dataclass
class RawDelivery:
    name: str  # folder name, e.g. "delivery_1"
    path: Path
    checksum: str  # changes if any delivered file changes
    tables: dict[str, pd.DataFrame]  # only the files present in this delivery
    warnings: list[str] = field(default_factory=list)


def load_format() -> dict:
    return json.loads(FORMAT_FILE.read_text(encoding="utf-8"))


def _checksum(paths: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda p: p.name):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def read_delivery(folder: Path) -> RawDelivery:
    """Read every known CSV in the folder. A delivery may leave files out
    (delivery_2 has no products.csv), but it must contain at least one."""
    folder = Path(folder)
    if not folder.is_dir():
        raise DeliveryError(f"Not a folder: {folder}")

    fmt = load_format()
    known_files = {spec["file"] for spec in fmt["files"].values()}
    tables: dict[str, pd.DataFrame] = {}
    found: list[Path] = []
    warnings: list[str] = []

    for table, spec in fmt["files"].items():
        path = folder / spec["file"]
        if not path.is_file():
            continue
        df = pd.read_csv(
            path,
            dtype=str,  # keep every value as text
            keep_default_na=False,  # "NULL", "n/a" and "" stay as they are
            encoding=fmt["encoding"],
        )
        missing = [c for c in spec["columns"] if c not in df.columns]
        if missing:
            raise DeliveryError(f"{path.name} is missing columns: {', '.join(missing)}")
        extra = [c for c in df.columns if c not in spec["columns"]]
        if extra:
            warnings.append(f"{path.name}: ignoring unknown columns {', '.join(extra)}")
        tables[table] = df[spec["columns"]]
        found.append(path)

    if not found:
        raise DeliveryError(f"No known CSV files in {folder} (expected any of: {', '.join(sorted(known_files))})")

    for path in sorted(folder.glob("*.csv")):
        if path.name not in known_files:
            warnings.append(f"ignoring unknown file {path.name}")

    return RawDelivery(
        name=folder.name,
        path=folder,
        checksum=_checksum(found),
        tables=tables,
        warnings=warnings,
    )
