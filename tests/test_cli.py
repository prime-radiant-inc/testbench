import dataclasses
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import make_record, save

import testbench.run
from testbench import cli
from testbench.batch import Batch, PlannedRun, load_batch, planned_runs
from testbench.cli import load_keys, main, run_batch
from testbench.record import RunRecord, read_record, write_record
from testbench.run import RunContext
from testbench.usage import Price, load_prices

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_ROOT = REPO_ROOT / "scenarios"
COMMIT = "22f0b463e7a5e579904dd6211a520321035526f7"


def batch_text(*, repeats: int = 2, parallel: int = 1, cap: float = 1.0,
               superpowers: str | None = None, harness: str = "stub", cli_version: str = "1",
               model: str = "gpt-6.1-sol", extra_pair: str = "",
               scenario: str = "execute-supplied-plan") -> str:
    arm_commit = f'superpowers = "{superpowers}"\n' if superpowers else ""
    return f"""\
name = "cli-test"
repeats = {repeats}
parallel = {parallel}
spend_cap_usd = {cap}
scenarios = ["{scenario}"]

[[arms]]
name = "a"
{arm_commit}
[[pairs]]
harness = "{harness}"
cli_version = "{cli_version}"
model = "{model}"
effort = "ok"
{extra_pair}"""


def write_batch(tmp_path: Path, **options: object) -> Path:
    path = tmp_path / "batch.toml"
    path.write_text(batch_text(**options))  # type: ignore[arg-type]
    return path


class FakeRunOne:
    """Stands in for `run_one`: writes a real record with the given spend and returns it."""

    def __init__(self, spend_usd: float | None) -> None:
        self.spend_usd = spend_usd
        self.calls: list[PlannedRun] = []

    def __call__(self, planned: PlannedRun, ctx: RunContext) -> RunRecord:
        self.calls.append(planned)
        folder = planned.folder(ctx.runs_root)
        folder.mkdir(parents=True, exist_ok=True)
        record = make_record(planned, spend_usd=self.spend_usd)
        write_record(folder, record)
        return record


def refuse_to_run(planned: PlannedRun, ctx: RunContext) -> RunRecord:
    raise AssertionError("no run should start")


@pytest.fixture
def batch_capped_at_one_run(tmp_path) -> Batch:
    return load_batch(write_batch(tmp_path, repeats=3, parallel=1, cap=1.0), SCENARIOS_ROOT)


@pytest.fixture
def fake_ctx(tmp_path, monkeypatch) -> RunContext:
    monkeypatch.setattr(cli, "run_one", FakeRunOne(spend_usd=1.0))
    return RunContext(
        runs_root=tmp_path / "runs",
        keys={"OPENAI_API_KEY": "stub-key"},
        prices_id="test-prices",
        prices={"gpt-6.1-sol": Price(2.0, 0.10, 2.5, 10.0)},
        superpowers_repo=None,
        cache_root=tmp_path / "cache",
    )


def test_load_keys_handles_export_and_quotes(tmp_path):
    f = tmp_path / "k.env"
    f.write_text('# c\nexport OPENAI_API_KEY="abc"\nANTHROPIC_API_KEY=def\n\n')
    assert load_keys(f) == {"OPENAI_API_KEY": "abc", "ANTHROPIC_API_KEY": "def"}


def test_load_keys_handles_single_quotes_and_spaces(tmp_path):
    f = tmp_path / "k.env"
    f.write_text("  OPENAI_API_KEY = 'a=b'  \n")
    assert load_keys(f) == {"OPENAI_API_KEY": "a=b"}


def test_load_keys_rejects_a_line_without_echoing_it(tmp_path):
    f = tmp_path / "k.env"
    f.write_text("OPENAI_API_KEY=abc\nsk-secret-value\n")
    with pytest.raises(ValueError, match="line 2") as error:
        load_keys(f)
    assert "sk-secret-value" not in str(error.value)


@pytest.mark.docker
def test_stub_batch_runs_and_reads_out(tmp_path):
    run = subprocess.run(["uv", "run", "testbench", "run", "batches/stub-smoke.toml",
                          "--runs-root", str(tmp_path)], capture_output=True, text=True,
                         cwd=REPO_ROOT)
    assert run.returncode == 0
    assert len(list(tmp_path.rglob("run.json"))) == 4
    out = subprocess.run(["uv", "run", "testbench", "readout", "batches/stub-smoke.toml",
                          "--runs-root", str(tmp_path)], capture_output=True, text=True,
                         cwd=REPO_ROOT).stdout
    assert "| Runs completed / planned | 2/2 | 2/2 |" in out


@pytest.mark.docker
def test_rerun_skips_complete_and_redoes_partial(tmp_path):
    cmd = ["uv", "run", "testbench", "run", "batches/stub-smoke.toml", "--runs-root", str(tmp_path)]
    subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    records = sorted(tmp_path.rglob("run.json"))
    kept_mtime = records[0].stat().st_mtime_ns
    records[1].unlink()
    subprocess.run(cmd, check=True, cwd=REPO_ROOT)
    assert records[0].stat().st_mtime_ns == kept_mtime and records[1].exists()


@pytest.mark.docker
def test_stub_batch_grades_every_run(tmp_path):
    common = ["batches/stub-smoke.toml", "--runs-root", str(tmp_path)]
    subprocess.run(["uv", "run", "testbench", "run", *common], check=True, cwd=REPO_ROOT)
    graded = subprocess.run(["uv", "run", "testbench", "grade", *common], capture_output=True,
                            text=True, cwd=REPO_ROOT)
    assert graded.returncode == 0
    assert len(list(tmp_path.rglob("grades/checks/grade.json"))) == 4


def test_spend_cap_stops_new_runs(batch_capped_at_one_run, fake_ctx):
    # run_one is replaced by a fake returning spend_usd=1.0; cap is 1.0; parallel is 1
    records = run_batch(batch_capped_at_one_run, fake_ctx)
    assert len(records) == 1


def test_existing_records_are_counted_not_rerun(batch_capped_at_one_run, fake_ctx):
    first = planned_runs(batch_capped_at_one_run)[0]
    folder = first.folder(fake_ctx.runs_root)
    folder.mkdir(parents=True)
    write_record(folder, make_record(first, spend_usd=1.0))
    records = run_batch(batch_capped_at_one_run, fake_ctx)
    assert records == [read_record(folder)]
    assert cli.run_one.calls == []  # type: ignore[attr-defined]


def test_existing_records_later_in_the_plan_count_before_any_run(batch_capped_at_one_run,
                                                                 fake_ctx):
    later = planned_runs(batch_capped_at_one_run)[1:]
    for planned in later:
        folder = planned.folder(fake_ctx.runs_root)
        folder.mkdir(parents=True)
        write_record(folder, make_record(planned, spend_usd=1.0))
    records = run_batch(batch_capped_at_one_run, fake_ctx)
    assert sorted(r.repeat for r in records) == [2, 3]
    assert cli.run_one.calls == []  # type: ignore[attr-defined]


def test_unknown_spend_counts_its_tokens_at_the_model_price_toward_the_cap(tmp_path, fake_ctx,
                                                                           monkeypatch):
    # make_record's tokens at the test price come to $0.04115:
    # (100*2.0 + 2000*0.10 + 300*2.5 + 4000*10.0) / 1e6
    monkeypatch.setattr(cli, "run_one", FakeRunOne(spend_usd=None))
    batch = load_batch(write_batch(tmp_path, repeats=3, cap=0.04), SCENARIOS_ROOT)
    records = run_batch(batch, fake_ctx)
    assert len(records) == 1 and records[0].spend_usd is None


def test_unknown_spend_below_the_cap_lets_the_batch_go_on(tmp_path, fake_ctx, monkeypatch):
    monkeypatch.setattr(cli, "run_one", FakeRunOne(spend_usd=None))
    batch = load_batch(write_batch(tmp_path, repeats=3, cap=0.13), SCENARIOS_ROOT)
    assert len(run_batch(batch, fake_ctx)) == 3


def test_a_run_with_no_tokens_counts_nothing_toward_the_cap(tmp_path, fake_ctx, monkeypatch):
    class NoTokens(FakeRunOne):
        def __call__(self, planned: PlannedRun, ctx: RunContext) -> RunRecord:
            record = dataclasses.replace(super().__call__(planned, ctx), tokens=None)
            write_record(planned.folder(ctx.runs_root), record)
            return record

    monkeypatch.setattr(cli, "run_one", NoTokens(spend_usd=None))
    batch = load_batch(write_batch(tmp_path, repeats=3, cap=0.01), SCENARIOS_ROOT)
    assert len(run_batch(batch, fake_ctx)) == 3


def test_runs_go_in_plan_order(tmp_path, fake_ctx, monkeypatch):
    fake = FakeRunOne(spend_usd=0.01)
    monkeypatch.setattr(cli, "run_one", fake)
    batch = load_batch(write_batch(tmp_path, repeats=4, parallel=1, cap=1.0), SCENARIOS_ROOT)
    run_batch(batch, fake_ctx)
    assert [p.repeat for p in fake.calls] == [1, 2, 3, 4]


def test_parallel_runs_all_run_and_report_each_finish(tmp_path, fake_ctx, monkeypatch):
    fake = FakeRunOne(spend_usd=0.01)
    monkeypatch.setattr(cli, "run_one", fake)
    batch = load_batch(write_batch(tmp_path, repeats=4, parallel=2, cap=1.0), SCENARIOS_ROOT)
    finished: list[tuple[PlannedRun, RunRecord]] = []
    records = run_batch(batch, fake_ctx, on_done=lambda *done: finished.append(done))
    assert sorted(p.repeat for p in fake.calls) == [1, 2, 3, 4]
    assert sorted(r.repeat for r in records) == [1, 2, 3, 4]
    assert sorted(r.repeat for _, r in finished) == [1, 2, 3, 4]
    assert all(planned.repeat == record.repeat for planned, record in finished)


def test_interrupted_run_is_reported_and_run_again(batch_capped_at_one_run, fake_ctx,
                                                   monkeypatch, capsys):
    # run_one itself clears the interrupted folder (tests/test_run_stub.py covers that)
    fake = FakeRunOne(spend_usd=0.01)
    monkeypatch.setattr(cli, "run_one", fake)
    first = planned_runs(batch_capped_at_one_run)[0]
    folder = first.folder(fake_ctx.runs_root)
    folder.mkdir(parents=True)
    records = run_batch(batch_capped_at_one_run, fake_ctx)
    assert len(records) == 3
    assert fake.calls[0] == first
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and "interrupted" in out and str(folder) in out


def test_spend_toward_cap_counts_user_calls_and_interrupted_folder_prior_spend(
    tmp_path, fake_ctx, monkeypatch,
):
    from testbench.harness.stub import StubHarness
    from testbench.meter import METER_LOG
    from testbench.run import run_one
    from testbench.usage import TokenCounts
    from testbench.user import USER_MODEL, append_user_call

    batch = load_batch(write_batch(tmp_path, repeats=3, cap=1.00), SCENARIOS_ROOT)
    plan = planned_runs(batch)

    # First run completed with $0.60 agent spend and $0.45 in user_calls.jsonl -> cap hit ($1.05 >= $1.00).
    folder1 = plan[0].folder(fake_ctx.runs_root)
    folder1.mkdir(parents=True)
    write_record(folder1, make_record(plan[0], spend_usd=0.60))
    prices = {**fake_ctx.prices, USER_MODEL: Price(4.0, 0.20, 5.0, 20.0)}
    # 22,500 output tokens at $20/M = $0.45
    append_user_call(folder1, USER_MODEL, TokenCounts(0, 0, 0, 22_500))
    ctx = dataclasses.replace(fake_ctx, prices=prices)
    records = run_batch(batch, ctx)
    assert len(records) == 1
    assert cli.run_one.calls == []  # type: ignore[attr-defined]

    # Separate test: interrupted run folder with prior user_calls spend gets retained across remove_tree.
    runs2 = tmp_path / "runs2"
    batch2 = load_batch(write_batch(tmp_path, repeats=2, cap=0.40), SCENARIOS_ROOT)
    p2 = planned_runs(batch2)[0]
    interrupted = p2.folder(runs2)
    interrupted.mkdir(parents=True)
    (interrupted / METER_LOG).write_text("")
    append_user_call(interrupted, USER_MODEL, TokenCounts(0, 0, 0, 22_500))  # $0.45 retained
    monkeypatch.setattr(testbench.run, "get_harness", lambda name: StubHarness())

    def fail_after_clean(*args, **kwargs):
        raise RuntimeError("stop before docker")

    monkeypatch.setattr(testbench.run, "_run_session", fail_after_clean)
    run_one(p2, RunContext(
        runs_root=runs2,
        keys={"OPENAI_API_KEY": "stub-key"},
        prices_id="test",
        prices=prices,
        superpowers_repo=None,
        cache_root=tmp_path / "cache",
    ))
    assert cli._spend_toward_cap([], prices, runs_root=runs2, batch_name=batch2.name) >= 0.45


def run_main(args: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> int:
    monkeypatch.delenv("TESTBENCH_KEYS_FILE", raising=False)
    return main([*args, "--runs-root", str(tmp_path / "runs"),
                 "--scenarios-root", str(SCENARIOS_ROOT)])


def test_run_prints_one_line_per_finished_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_one", FakeRunOne(spend_usd=0.04))
    batch_file = write_batch(tmp_path, repeats=2, cap=1.0)
    assert run_main(["run", str(batch_file)], monkeypatch, tmp_path) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("cli-test/execute-supplied-plan/a/stub-1-gpt-6.1-sol-ok/01-")
    assert "completed" in lines[0] and "$0.04" in lines[0] and "60 s" in lines[0]


def test_run_says_when_the_cap_stopped_the_batch(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_one", FakeRunOne(spend_usd=0.6))
    batch_file = write_batch(tmp_path, repeats=4, cap=1.0)
    assert run_main(["run", str(batch_file)], monkeypatch, tmp_path) == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert last == ("the spend cap of $1.00 stopped the batch: $1.20 counts toward the cap so "
                    "far, 2 run(s) not started")


def test_run_leaves_saving_the_price_table_to_the_readout(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "run_one", FakeRunOne(spend_usd=0.01))
    batch_file = write_batch(tmp_path, repeats=1)
    assert run_main(["run", str(batch_file)], monkeypatch, tmp_path) == 0
    assert not (tmp_path / "runs/cli-test/prices.toml").exists()


def test_run_context_keeps_its_keys_out_of_its_repr(fake_ctx):
    assert "stub-key" not in repr(fake_ctx) and "keys" not in repr(fake_ctx)


def test_run_with_a_stub_batch_gives_the_meter_the_stub_key(tmp_path, monkeypatch):
    seen: list[RunContext] = []

    def remember_ctx(planned: PlannedRun, ctx: RunContext) -> RunRecord:
        seen.append(ctx)
        return FakeRunOne(spend_usd=0.0)(planned, ctx)

    monkeypatch.setattr(cli, "run_one", remember_ctx)
    batch_file = write_batch(tmp_path, repeats=1)
    assert run_main(["run", str(batch_file)], monkeypatch, tmp_path) == 0
    assert set(seen[0].keys.values()) == {"stub-key"}
    assert seen[0].runs_root.is_absolute() and seen[0].cache_root.is_absolute()


def test_run_refuses_a_real_pair_without_a_keys_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    batch_file = write_batch(tmp_path, harness="codex")
    assert run_main(["run", str(batch_file)], monkeypatch, tmp_path) == 1
    assert "keys file" in capsys.readouterr().err


def test_run_refuses_a_keys_file_that_does_not_exist(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    batch_file = write_batch(tmp_path, harness="codex")
    missing = tmp_path / "missing.env"
    args = ["run", str(batch_file), "--keys-file", str(missing)]
    assert run_main(args, monkeypatch, tmp_path) == 1
    assert str(missing) in capsys.readouterr().err


def test_run_refuses_a_batch_mixing_stub_and_real_pairs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    keys = tmp_path / "k.env"
    keys.write_text("OPENAI_API_KEY=abc\n")
    real_pair = ('\n[[pairs]]\nharness = "codex"\ncli_version = "0.166.0"\n'
                 'model = "gpt-6.1-sol"\neffort = "high"\n')
    batch_file = write_batch(tmp_path, extra_pair=real_pair)
    assert run_main(["run", str(batch_file), "--keys-file", str(keys)], monkeypatch, tmp_path) == 1
    assert "stub" in capsys.readouterr().err


def run_real_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keys_text: str, *,
                  harness: str = "codex", cli_version: str = "0.166.0",
                  scenario: str = "execute-supplied-plan") -> int:
    keys = tmp_path / "k.env"
    keys.write_text(keys_text)
    batch_file = write_batch(tmp_path, harness=harness, cli_version=cli_version,
                             scenario=scenario)
    return run_main(["run", str(batch_file), "--keys-file", str(keys)], monkeypatch, tmp_path)


def test_run_starts_a_real_pair_whose_key_is_in_the_keys_file(tmp_path, monkeypatch):
    fake = FakeRunOne(spend_usd=0.01)
    monkeypatch.setattr(cli, "run_one", fake)
    assert run_real_pair(tmp_path, monkeypatch, "OPENAI_API_KEY=sk-good\n") == 0
    assert len(fake.calls) == 2


def test_run_refuses_an_unknown_harness_before_any_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    assert run_real_pair(tmp_path, monkeypatch, "OPENAI_API_KEY=sk-good\n", harness="codx") == 1
    assert "unknown harness 'codx'" in capsys.readouterr().err


def test_run_refuses_a_codex_version_the_harness_refuses(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    keys = "OPENAI_API_KEY=sk-good\n"
    assert run_real_pair(tmp_path, monkeypatch, keys, cli_version="0.152.0") == 1
    assert "0.153.0 is the first version" in capsys.readouterr().err


@pytest.mark.parametrize(
    "keys_text",
    ["ANTHROPIC_API_KEY=sk-other-secret\n", "OPENAI_API_KEY=\n",
     'OPENAI_API_KEY="sk-half secret"\n', "OPENAI_API_KEY=sk-tab\tsecret\n"],
    ids=["missing", "empty", "space", "tab"],
)
def test_run_refuses_a_missing_or_malformed_key_naming_it_but_not_its_value(
    tmp_path, monkeypatch, capsys, keys_text
):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    assert run_real_pair(tmp_path, monkeypatch, keys_text) == 1
    err = capsys.readouterr().err
    assert "OPENAI_API_KEY" in err and "secret" not in err


@pytest.mark.parametrize("keys_text", [
    "OPENAI_API_KEY=sk-good\n", "OPENAI_API_KEY=sk-good\nANTHROPIC_API_KEY=\n",
    "OPENAI_API_KEY=sk-good\nANTHROPIC_API_KEY=sk-user secret\n"], ids=["missing", "empty", "space"])
def test_run_refuses_a_sheet_scenario_without_the_users_key(tmp_path, monkeypatch, capsys,
                                                             keys_text):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    assert run_real_pair(tmp_path, monkeypatch, keys_text, scenario="talk-react-todo") == 1
    err = capsys.readouterr().err
    assert "the keys file's ANTHROPIC_API_KEY is missing, empty or holds whitespace" in err
    assert "secret" not in err


def test_run_refuses_a_sheet_scenario_when_the_users_model_has_no_price(tmp_path, monkeypatch,
                                                                         capsys):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    prices = tmp_path / "prices.toml"
    prices.write_text('id = "no-user"\n\n[models."gpt-6.1-sol"]\nuncached_input = 2.0\n'
                      "cache_read = 0.10\ncache_write = 2.50\noutput = 10.0\n")
    monkeypatch.setattr(cli, "PRICES_FILE", prices)
    keys = "OPENAI_API_KEY=sk-good\nANTHROPIC_API_KEY=sk-user\n"
    assert run_real_pair(tmp_path, monkeypatch, keys, scenario="talk-react-todo") == 1
    assert (f"{prices} has no price for claude-opus-5-5, the stand-in user's model, so its "
            "spend could not be counted") in capsys.readouterr().err


def test_run_starts_a_sheet_scenario_whose_users_key_is_in_the_keys_file(tmp_path, monkeypatch):
    fake = FakeRunOne(spend_usd=0.01)
    monkeypatch.setattr(cli, "run_one", fake)
    keys = "OPENAI_API_KEY=sk-good\nANTHROPIC_API_KEY=sk-user\n"
    assert run_real_pair(tmp_path, monkeypatch, keys, scenario="talk-react-todo") == 0
    assert len(fake.calls) == 2


def test_a_stub_batch_with_a_sheet_scenario_is_not_refused_for_its_keys(tmp_path, monkeypatch):
    fake = FakeRunOne(spend_usd=0.0)
    monkeypatch.setattr(cli, "run_one", fake)
    batch_file = write_batch(tmp_path, repeats=1, scenario="talk-react-todo")
    assert run_main(["run", str(batch_file)], monkeypatch, tmp_path) == 0
    assert len(fake.calls) == 1


def test_run_refuses_a_commit_without_a_superpowers_repo(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    batch_file = write_batch(tmp_path, superpowers=COMMIT)
    assert run_main(["run", str(batch_file)], monkeypatch, tmp_path) == 1
    assert "--superpowers-repo" in capsys.readouterr().err


def test_run_refuses_a_model_with_no_price(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    batch_file = write_batch(tmp_path, model="gpt-unpriced")
    assert run_main(["run", str(batch_file)], monkeypatch, tmp_path) == 1
    assert "gpt-unpriced" in capsys.readouterr().err


def test_run_refuses_a_batch_file_that_does_not_load(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "run_one", refuse_to_run)
    batch_file = tmp_path / "batch.toml"
    batch_file.write_text(batch_text().replace("repeats", "repeat"))
    assert run_main(["run", str(batch_file)], monkeypatch, tmp_path) == 1
    assert "repeat" in capsys.readouterr().err


def test_readout_writes_readout_md_and_prints_it(tmp_path, monkeypatch, capsys):
    batch_file = write_batch(tmp_path, repeats=1)
    batch = load_batch(batch_file, SCENARIOS_ROOT)
    save(tmp_path / "runs", planned_runs(batch)[0])
    assert run_main(["readout", str(batch_file)], monkeypatch, tmp_path) == 0
    written = (tmp_path / "runs/cli-test/readout.md").read_text()
    assert "| Runs completed / planned | 1/1 |" in written
    assert capsys.readouterr().out == written


def test_readout_prices_with_the_repository_table_and_saves_a_copy(tmp_path, monkeypatch):
    batch_file = write_batch(tmp_path, repeats=1)
    batch = load_batch(batch_file, SCENARIOS_ROOT)
    save(tmp_path / "runs", planned_runs(batch)[0], spend=0.10)
    assert run_main(["readout", str(batch_file)], monkeypatch, tmp_path) == 0
    prices_id, _ = load_prices(REPO_ROOT / "prices.toml")
    written = (tmp_path / "runs/cli-test/readout.md").read_text()
    assert f"Price table: {prices_id}\n" in written
    assert "| Spend per run | $0.10 (0.10–0.10) |" in written
    saved = tmp_path / "runs/cli-test/prices.toml"
    assert saved.read_bytes() == (REPO_ROOT / "prices.toml").read_bytes()


def test_page_command_writes_both_files(tmp_path, monkeypatch, capsys):
    batch_file = write_batch(tmp_path, repeats=1)
    folder = save(tmp_path / "runs", planned_runs(load_batch(batch_file, SCENARIOS_ROOT))[0])
    assert run_main(["page", str(batch_file)], monkeypatch, tmp_path) == 0
    batch_folder = tmp_path / "runs/cli-test"
    page = (batch_folder / "page.html").read_text()
    assert page.startswith("<!DOCTYPE html>") and "<h1>cli-test</h1>" in page
    attempts = (batch_folder / "attempts.csv").read_text().splitlines()
    assert len(attempts) == 2 and attempts[1].endswith(str(folder.relative_to(tmp_path / "runs")))
    assert capsys.readouterr().out == f"{batch_folder / 'page.html'}\n"


@pytest.mark.parametrize("command", ["readout", "noise"])
def test_a_report_leaves_a_malformed_meter_log_to_raise(command, tmp_path, monkeypatch):
    batch_file = write_batch(tmp_path, repeats=1)
    folder = save(tmp_path / "runs", planned_runs(load_batch(batch_file, SCENARIOS_ROOT))[0])
    (folder / "meter.jsonl").write_text("not json\n")
    with pytest.raises(json.JSONDecodeError):
        run_main([command, str(batch_file)], monkeypatch, tmp_path)


@pytest.mark.parametrize("meter_log", [None, '{"method": "POST", "pa'])
@pytest.mark.parametrize("command", ["readout", "noise", "page"])
def test_a_failed_run_whose_meter_log_cannot_be_read_has_unknown_spend(
    command, meter_log, tmp_path, monkeypatch, capsys
):
    # The run recorded infra_error because its meter log could not be read; the reports
    # re-read the same log.
    batch_file = write_batch(tmp_path, repeats=2)
    first, second = planned_runs(load_batch(batch_file, SCENARIOS_ROOT))
    save(tmp_path / "runs", first)
    failed = save(tmp_path / "runs", second, status="infra_error", ended="broke",
                  detail="the meter log could not be read", spend_usd=None)
    if meter_log is None:
        (failed / "meter.jsonl").unlink()
    else:
        (failed / "meter.jsonl").write_text(meter_log)
    assert run_main([command, str(batch_file)], monkeypatch, tmp_path) == 0
    assert capsys.readouterr().err == ""
    if command == "readout":
        written = (tmp_path / "runs/cli-test/readout.md").read_text()
        assert "| Runs completed / planned | 1/2 |" in written
        assert "infra_error: the meter log could not be read" in written
    if command == "page":
        page = (tmp_path / "runs/cli-test/page.html").read_text()
        assert "spend unknown" in page


def test_page_command_reports_a_faulty_observe_file(tmp_path, monkeypatch, capsys):
    scenarios_root = tmp_path / "scenarios"
    shutil.copytree(SCENARIOS_ROOT / "execute-supplied-plan",
                    scenarios_root / "execute-supplied-plan")
    observe_file = scenarios_root / "execute-supplied-plan/checks/observe.toml"
    observe_file.write_text('[[said]]\nname = "Broken"\npattern = "(unclosed"\n')
    batch_file = write_batch(tmp_path, repeats=1)
    save(tmp_path / "runs", planned_runs(load_batch(batch_file, scenarios_root))[0])
    monkeypatch.delenv("TESTBENCH_KEYS_FILE", raising=False)
    assert main(["page", str(batch_file), "--runs-root", str(tmp_path / "runs"),
                 "--scenarios-root", str(scenarios_root)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (f"testbench: {observe_file}: the pattern of 'Broken' does not "
                            "compile: missing ), unterminated subpattern at position 0\n")


def test_noise_command_writes_and_prints(tmp_path, monkeypatch, capsys):
    second_arm = f'\n[[arms]]\nname = "b"\nsuperpowers = "{COMMIT}"\n'
    batch_file = tmp_path / "batch.toml"
    batch_file.write_text(batch_text(repeats=1, superpowers=COMMIT) + second_arm)
    for planned in planned_runs(load_batch(batch_file, SCENARIOS_ROOT)):
        save(tmp_path / "runs", planned)
    assert run_main(["noise", str(batch_file)], monkeypatch, tmp_path) == 0
    written = (tmp_path / "runs/cli-test/noise.md").read_text()
    assert "| Time per run | 2 | 50 s | 50 s | 50 s | 1.0× | 50 s | 50 s | – |" in written
    assert capsys.readouterr().out == written

    differing = tmp_path / "differing.toml"
    differing.write_text(batch_text(repeats=1, superpowers=COMMIT) + '\n[[arms]]\nname = "b"\n')
    assert run_main(["noise", str(differing)], monkeypatch, tmp_path) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("testbench: ")
    assert f"a ({COMMIT})" in captured.err and "b (none)" in captured.err
