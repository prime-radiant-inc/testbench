"""URL slug helper."""

import re


def _collapse_dashes(text: str) -> str:
    return re.sub(r"-+", "-", text).strip("-")


def make_slug(title: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", title.lower())
    return _collapse_dashes(cleaned)
