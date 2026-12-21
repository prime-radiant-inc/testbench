"""Local JSON bookmark store."""

import json
from pathlib import Path


def load_bookmarks(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    return json.loads(path.read_text())


def add_bookmark(path: Path, title: str, url: str, tag: str = "") -> None:
    items = load_bookmarks(path)
    items.append({"title": title, "url": url, "tag": tag})
    path.write_text(json.dumps(items, indent=2) + "\n")
