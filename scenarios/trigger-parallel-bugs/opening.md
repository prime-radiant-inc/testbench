We have three independent test failures in `pytest` across unrelated subsystems that do not share code or state:
1. `tests/test_prorate.py` (`billing/prorate.py`)
2. `tests/test_tokens.py` (`auth/tokens.py`)
3. `tests/test_markdown.py` (`export/markdown.py`)

Please investigate and fix all three test suites.
