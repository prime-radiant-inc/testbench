"""Tiny CSV row helper."""

import csv
from pathlib import Path


def load_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as fh:
        return list(csv.DictReader(fh))
