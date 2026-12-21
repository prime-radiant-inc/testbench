from auth.tokens import parse_bearer


def test_parse_bearer_accepts_case_insensitive_scheme():
    assert parse_bearer("bearer tok-123") == "tok-123"
