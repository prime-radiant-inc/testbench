from pathlib import Path

import pytest

from testbench.batch import Pair, load_batch, planned_runs

SCENARIOS_ROOT = Path(__file__).resolve().parent.parent / "scenarios"

BATCH_TEXT = """\
name = "step1"
repeats = 3
parallel = 4
spend_cap_usd = 40.0
scenarios = ["execute-supplied-plan"]

[[arms]]
name = "v7.0.2"
superpowers = "22f0b463e7a5e579904dd6211a520321035526f7"

[[arms]]
name = "none"

[[pairs]]
harness = "codex"
cli_version = "0.166.0"
model = "gpt-6.1-sol"
effort = "high"

[[pairs]]
harness = "claude-code"
cli_version = "3.4.0"
model = "claude-opus-5-5"
effort = "high"
"""


@pytest.fixture
def scenarios_root():
    return SCENARIOS_ROOT


@pytest.fixture
def batch_file(tmp_path):
    f = tmp_path / "batch.toml"
    f.write_text(BATCH_TEXT)
    return f


def test_plan_size_and_interleaving(batch_file, scenarios_root):
    runs = planned_runs(load_batch(batch_file, scenarios_root))   # 1 scenario, 2 arms, 2 pairs, 3 repeats
    assert len(runs) == 12
    assert [r.arm.name for r in runs[:4]] == ["v7.0.2", "none", "v7.0.2", "none"]
    assert [r.repeat for r in runs[:4]] == [1, 1, 1, 1]


def test_folder_carries_hash_and_commit(batch_file, scenarios_root, tmp_path):
    run = planned_runs(load_batch(batch_file, scenarios_root))[0]
    folder = run.folder(tmp_path)
    assert folder.parent == tmp_path / "step1" / "execute-supplied-plan" / "v7.0.2" / run.pair.slug
    assert folder.name == f"01-{run.scenario.content_hash}-22f0b463e7a5"


def test_none_arm_folder_says_none(batch_file, scenarios_root, tmp_path):
    run = planned_runs(load_batch(batch_file, scenarios_root))[1]
    assert run.folder(tmp_path).name.endswith("-none")


def test_branch_name_is_rejected(tmp_path, scenarios_root):
    f = tmp_path / "b.toml"
    f.write_text(BATCH_TEXT.replace("22f0b463e7a5e579904dd6211a520321035526f7", "main"))
    with pytest.raises(ValueError, match="exact commit"):
        load_batch(f, scenarios_root)


@pytest.mark.parametrize(
    ("original", "typo", "table"),
    [
        ('spend_cap_usd = 40.0', 'spend_cap = 40.0', "batch"),
        ('superpowers = "22f0', 'superpower = "22f0', "arm 'v7.0.2'"),
        ('effort = "high"\n\n[[pairs]]', 'efort = "high"\n\n[[pairs]]', "pair 1"),
    ],
)
def test_unknown_key_is_rejected_naming_key_and_table(tmp_path, scenarios_root, original, typo,
                                                      table):
    f = tmp_path / "b.toml"
    f.write_text(BATCH_TEXT.replace(original, typo, 1))
    bad_key = typo.split(" ")[0]
    with pytest.raises(ValueError, match=f"unknown key '{bad_key}' in the {table} table"):
        load_batch(f, scenarios_root)


def test_pair_slug_is_path_safe():
    assert Pair("codex", "0.166.0", "openai/gpt 6", "high").slug == "codex-0.166.0-openai-gpt-6-high"


def test_two_arms_with_one_name_are_rejected_naming_it(tmp_path, scenarios_root):
    # Arms with one name would share run folders and overwrite each other's runs.
    f = tmp_path / "b.toml"
    f.write_text(BATCH_TEXT.replace('name = "none"', 'name = "v7.0.2"'))
    with pytest.raises(ValueError, match="two arms are named 'v7.0.2'"):
        load_batch(f, scenarios_root)


def test_two_pairs_with_one_folder_name_are_rejected_naming_it(tmp_path, scenarios_root):
    # "gpt 6" and "gpt/6" both become "gpt-6" in a folder name.
    f = tmp_path / "b.toml"
    f.write_text(BATCH_TEXT.replace('model = "gpt-6.1-sol"', 'model = "gpt 6"')
                 .replace('harness = "claude-code"\ncli_version = "3.4.0"\nmodel = "claude-opus-5-5"',
                          'harness = "codex"\ncli_version = "0.166.0"\nmodel = "gpt/6"'))
    with pytest.raises(ValueError, match="two pairs have the folder name 'codex-0.166.0-gpt-6-high'"):
        load_batch(f, scenarios_root)


def test_worktree_arm_includes_codex_marketplace_manifest_rejects_internal_private_symlinks_and_refreshes_pin_on_rerun(
    tmp_path, scenarios_root, monkeypatch
):
    import json
    import stat
    import subprocess

    from conftest import make_record

    from testbench import cli
    from testbench.batch import WORKTREE_PINS_FILE, stage_worktree
    from testbench.record import write_record
    from testbench.run import RunContext
    from testbench.usage import Price

    src = tmp_path / "sp"
    src.mkdir()
    git = ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    (src / "skills/using-superpowers").mkdir(parents=True)
    (src / "skills/using-superpowers/SKILL.md").write_text("v1\n")
    (src / ".agents/plugins").mkdir(parents=True)
    (src / ".agents/plugins/marketplace.json").write_text('{"name":"superpowers-dev"}\n')
    (src / ".gitattributes").write_text("skills/*/scripts/* text eol=lf\n")
    (src / "hooks").mkdir()
    (src / "hooks/session-start").write_text("#!/bin/sh\necho hi\n")
    (src / "hooks/session-start").chmod(0o755)
    (src / ".private-journal").mkdir()
    (src / ".private-journal/secret.md").write_text("private!\n")
    (src / ".claude").mkdir()
    (src / ".claude/settings.local.json").write_text("{}\n")
    (src / "evals").mkdir()
    (src / "evals/notes.md").write_text("eval\n")
    subprocess.run([*git, "add", ".agents/plugins/marketplace.json", ".gitattributes", "hooks/session-start", "skills"], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)

    # Dirty unstaged skill edit + valid internal allowlisted symlink.
    (src / "skills/using-superpowers/SKILL.md").write_text("v1 dirty\n")
    (src / "skills/alias.md").symlink_to("using-superpowers/SKILL.md")

    cache = tmp_path / "cache"
    pin1, staged1 = stage_worktree(src, cache)
    assert pin1.startswith("wt-") and len(pin1) == 15
    assert (staged1 / ".agents/plugins/marketplace.json").is_file()
    assert (staged1 / ".gitattributes").read_text() == "skills/*/scripts/* text eol=lf\n"
    assert (staged1 / "skills/alias.md").is_file() and not (staged1 / "skills/alias.md").is_symlink()
    assert bool((staged1 / "hooks/session-start").stat().st_mode & stat.S_IXUSR)
    assert not (staged1 / ".private-journal").exists()
    assert not (staged1 / ".claude").exists()
    assert not (staged1 / "evals").exists()

    # External symlink rejected
    (src / "skills/evil").symlink_to("/etc/hosts")
    with pytest.raises(ValueError, match="symlink"):
        stage_worktree(src, cache)
    (src / "skills/evil").unlink()

    # Internal symlink pointing into unallowlisted `.private-journal` rejected
    (src / "skills/leak").symlink_to("../.private-journal/secret.md")
    with pytest.raises(ValueError, match="symlink"):
        stage_worktree(src, cache)
    (src / "skills/leak").unlink()

    # Running a batch updates `.worktree-pins.json` and records `superpowers_worktree`
    batch_file = tmp_path / "wt.toml"
    batch_file.write_text(
        f"""\
name = "wt-batch"
repeats = 1
parallel = 1
spend_cap_usd = 10.0
scenarios = ["execute-supplied-plan"]

[[arms]]
name = "dirty"
superpowers = "worktree:{src}"

[[pairs]]
harness = "stub"
cli_version = "1"
model = "gpt-6.1-sol"
effort = "none"
"""
    )
    runs_root = tmp_path / "runs"
    recorded = []

    def fake_run_one(planned, ctx):
        folder = planned.folder(ctx.runs_root)
        folder.mkdir(parents=True, exist_ok=True)
        rec = make_record(
            planned,
            superpowers_worktree=planned.folder(ctx.runs_root).name.rsplit("-", 2)[-2]
            if False
            else None,
        )
        from dataclasses import replace

        pin_map = json.loads((ctx.runs_root / planned.batch / WORKTREE_PINS_FILE).read_text())
        rec = replace(rec, superpowers_worktree=pin_map[planned.arm.name])
        write_record(folder, rec)
        recorded.append(rec)
        return rec

    monkeypatch.setattr(cli, "run_one", fake_run_one)
    ctx = RunContext(
        runs_root=runs_root,
        keys={"OPENAI_API_KEY": "k"},
        prices_id="p1",
        prices={"gpt-6.1-sol": Price(2.0, 0.1, 2.5, 10.0)},
        superpowers_repo=None,
        cache_root=cache,
    )
    batch = load_batch(batch_file, scenarios_root)
    cli.run_batch(batch, ctx)
    assert recorded[-1].superpowers_worktree == pin1
    pins_file = runs_root / "wt-batch" / WORKTREE_PINS_FILE
    assert json.loads(pins_file.read_text()) == {"dirty": pin1}

    # Edit SKILL.md AFTER run -> planned folder via read_worktree_pins still finds pin1 for grade/readout/page
    (src / "skills/using-superpowers/SKILL.md").write_text("v2 edited\n")
    assert planned_runs(batch)[0].folder(runs_root).name.endswith(f"-{pin1}")

    # Re-running updates `.worktree-pins.json` to a NEW wt-<12-hex> and triggers a fresh run
    cli.run_batch(batch, ctx)
    pin2 = json.loads(pins_file.read_text())["dirty"]
    assert pin2 != pin1 and pin2.startswith("wt-")
    assert len(recorded) == 2 and recorded[-1].superpowers_worktree == pin2


def test_unmodified_opening_keeps_published_scenario_hash_and_noise_stays_arm_grouped_under_compare_pairs(
    tmp_path, scenarios_root
):
    from conftest import PRICES, PRICES_ID, priced_call, save

    from testbench.noise import render_noise

    b_path = tmp_path / "o.toml"
    b_path.write_text(
        """\
name = "opening-test"
repeats = 2
parallel = 1
spend_cap_usd = 5.0
compare = "pairs"
scenarios = ["execute-supplied-plan"]

[[arms]]
name = "plain"

[[arms]]
name = "prepended"
opening_prepend = ""

[[pairs]]
harness = "stub"
cli_version = "1"
model = "gpt-6.1-sol"
effort = "none"
"""
    )
    batch = load_batch(b_path, scenarios_root)
    runs = planned_runs(batch)
    plain, empty_prepend = runs[0], runs[1]
    assert plain.effective_opening == plain.scenario.opening
    assert plain.folder(tmp_path).name == f"01-{plain.scenario.content_hash}-none"
    assert empty_prepend.effective_opening == plain.scenario.opening
    assert empty_prepend.folder(tmp_path).name == f"01-{plain.scenario.content_hash}-none"

    b_mod = tmp_path / "mod.toml"
    b_mod.write_text(b_path.read_text().replace('opening_prepend = ""', 'opening_prepend = "Note:"'))
    mod_runs = planned_runs(load_batch(b_mod, scenarios_root))
    assert mod_runs[1].effective_opening.startswith("Note:")
    assert not mod_runs[1].folder(tmp_path).name.startswith(f"01-{plain.scenario.content_hash}-")

    # Mutually exclusive override + prepend
    b_bad = tmp_path / "bad.toml"
    b_bad.write_text(
        b_path.read_text().replace(
            'opening_prepend = ""', 'opening_prepend = "a"\nopening_override = "b"'
        )
    )
    with pytest.raises(ValueError, match="opening_override"):
        load_batch(b_bad, scenarios_root)

    # render_noise stays arm-grouped even when compare == "pairs"
    runs_root = tmp_path / "noise-runs"
    for r in runs:
        save(runs_root, r, calls=[priced_call(0.10, model="gpt-6.1-sol")])
    noise = render_noise(batch, runs_root, PRICES_ID, PRICES)
    assert "| plain median | prepended median |" in noise
