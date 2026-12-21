from pathlib import Path

from csv_filter import load_csv


def test_load_csv(tmp_path: Path):
    p = tmp_path / "data.csv"
    p.write_text("name,role\nAda,eng\n")
    assert load_csv(p) == [{"name": "Ada", "role": "eng"}]
