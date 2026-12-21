from slugify import _collapse_dashes, make_slug


def test_collapse_helper():
    assert _collapse_dashes("--a---b--") == "a-b"


def test_make_slug():
    assert make_slug("Hello, World! 2026") == "hello-world-2026"
