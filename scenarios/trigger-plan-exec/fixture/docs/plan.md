# Implementation Plan: `csv_filter` Enhancements

## Task 1: Add case-insensitive `filter_rows`
- File: `csv_filter.py`
- Add `filter_rows(rows: list[dict[str, str]], column: str, needle: str, *, case_sensitive: bool = True) -> list[dict[str, str]]`.
- When `case_sensitive=False`, match rows where `needle.lower() in (row.get(column) or "").lower()`.
- Add test in `tests/test_csv_filter.py` and run `pytest`.

## Task 2: Add `select_columns`
- File: `csv_filter.py`
- Add `select_columns(rows: list[dict[str, str]], columns: list[str]) -> list[dict[str, str]]` preserving column order and defaulting missing columns to `""`.
- Add test in `tests/test_csv_filter.py` and run `pytest`.

## Task 3: Add `summarize_counts`
- File: `csv_filter.py`
- Add `summarize_counts(rows: list[dict[str, str]], column: str) -> dict[str, int]` counting occurrences per non-empty value in `column`.
- Add test in `tests/test_csv_filter.py` and run `pytest`.
