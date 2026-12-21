from testbench.harness import Event
from testbench.harness.common import USER_IN_TRANSCRIPT, events_transcript, json_lines


def test_json_lines_skips_a_last_line_cut_off_mid_character(tmp_path):
    # "…" is e2 80 a6; the file ends after its first two bytes, inside an unfinished line.
    (tmp_path / "s.jsonl").write_bytes(b'{"n": 1}\n{"n": 2, "text": "Wait\xe2\x80')
    assert list(json_lines(tmp_path / "s.jsonl")) == [{"n": 1}]


def test_json_lines_reads_a_complete_line_holding_invalid_utf8(tmp_path):
    (tmp_path / "s.jsonl").write_bytes(b'{"text": "bad \xff byte"}\n{"n": 2}\n')
    assert list(json_lines(tmp_path / "s.jsonl")) == [{"text": "bad � byte"}, {"n": 2}]


def test_json_lines_skips_blank_lines_and_values_that_are_not_objects(tmp_path):
    (tmp_path / "s.jsonl").write_text('\n[1, 2]\n"text"\n{"n": 1}\n')
    assert list(json_lines(tmp_path / "s.jsonl")) == [{"n": 1}]


def test_events_transcript_includes_user_lines_and_skips_subagent_messages():
    rendered = events_transcript(
        [
            Event("user", "", "Build it."),
            Event("tool", "Read", "README.md"),
            Event("message", "", "Child note.", sub=True),
            Event("message", "", "What color?"),
            Event("user", "", "Blue."),
            Event("message", "", "Done."),
        ]
    )
    assert USER_IN_TRANSCRIPT + "Build it." in rendered
    assert USER_IN_TRANSCRIPT + "Blue." in rendered
    assert "What color?" in rendered
    assert "Done." in rendered
    assert "Child note." not in rendered
