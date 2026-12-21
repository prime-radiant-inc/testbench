from pathlib import Path

import pytest

from testbench.batch import Arm, Batch, Pair, load_batch, planned_runs
from testbench.usage import load_prices

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_ROOT = ROOT / "scenarios"
BATCH_FILES = sorted((ROOT / "batches").glob("*.toml"))


@pytest.mark.parametrize("path", BATCH_FILES, ids=lambda path: path.name)
def test_batch_file_loads(path: Path) -> None:
    load_batch(path, SCENARIOS_ROOT)


def test_step1_batch_is_the_planned_first_batch() -> None:
    batch = load_batch(ROOT / "batches" / "step1.toml", SCENARIOS_ROOT)

    assert len(planned_runs(batch)) == 12
    assert batch.spend_cap_usd == 40.0
    assert batch.arms == (
        Arm("v7.0.2", "22f0b463e7a5e579904dd6211a520321035526f7"),
        Arm("none", None),
    )
    assert batch.pairs == (
        Pair("codex", "0.166.0", "gpt-6.1-sol", "high"),
        Pair("claude-code", "2.1.321", "claude-opus-5-5", "high"),
    )


SUPERPOWERS_COMMIT = "22f0b463e7a5e579904dd6211a520321035526f7"
STEP2_PAIRS = (
    Pair("codex", "0.166.0", "gpt-6.1-sol", "high"),
    Pair("claude-code", "2.1.321", "claude-opus-5-5", "high"),
)
NOISE_SCENARIOS = ["execute-supplied-plan", "config-lexer", "usage-billing"]


def test_step2_calibration_batch_is_a_small_trial() -> None:
    batch = load_batch(ROOT / "batches" / "step2-calibration.toml", SCENARIOS_ROOT)

    assert len(planned_runs(batch)) == 16
    assert batch.spend_cap_usd == 25.0
    assert [scenario.name for scenario in batch.scenarios] == ["config-lexer", "usage-billing"]
    assert batch.arms == (Arm("v7.0.2", SUPERPOWERS_COMMIT), Arm("none", None))
    assert batch.pairs == STEP2_PAIRS


def test_step2_noise_superpowers_has_the_same_commit_on_both_arms() -> None:
    batch = load_batch(ROOT / "batches" / "step2-noise-superpowers.toml", SCENARIOS_ROOT)

    assert len(planned_runs(batch)) == 120
    assert batch.arms == (Arm("a", SUPERPOWERS_COMMIT), Arm("b", SUPERPOWERS_COMMIT))
    assert [scenario.name for scenario in batch.scenarios] == NOISE_SCENARIOS
    assert batch.pairs == STEP2_PAIRS


def test_step2_noise_none_has_no_plugin_on_either_arm() -> None:
    batch = load_batch(ROOT / "batches" / "step2-noise-none.toml", SCENARIOS_ROOT)

    assert len(planned_runs(batch)) == 120
    assert batch.arms == (Arm("a", None), Arm("b", None))
    assert [scenario.name for scenario in batch.scenarios] == NOISE_SCENARIOS
    assert batch.pairs == STEP2_PAIRS


def test_brainstorming_first_reply_compares_four_releases_on_three_openings() -> None:
    batch = load_batch(ROOT / "batches" / "brainstorming-first-reply.toml", SCENARIOS_ROOT)

    assert len(planned_runs(batch)) == 24 * batch.repeats
    assert [scenario.name for scenario in batch.scenarios] == [
        "brainstorm-dry-run-flag", "brainstorm-react-todo", "brainstorm-habit-tracker",
    ]
    assert batch.arms == (
        Arm("v6.4.2", "8ca22dba9a94f28898bbce59f2537ff4d87c747d"),
        Arm("v7.0.0", "bb92a77741419a4ab5f06e711a283343f1ada0c3"),
        Arm("v7.0.1", "2ce8aa15d05bd57213e6f746f953aafb7ded7a8b"),
        Arm("v7.0.2", SUPERPOWERS_COMMIT),
    )
    assert batch.pairs == STEP2_PAIRS


def test_brainstorming_with_user_holds_the_first_reply_comparison_as_conversations() -> None:
    batch = load_batch(ROOT / "batches" / "brainstorming-with-user.toml", SCENARIOS_ROOT)
    first_reply = load_batch(ROOT / "batches" / "brainstorming-first-reply.toml", SCENARIOS_ROOT)

    assert [scenario.name for scenario in batch.scenarios] == [
        "talk-dry-run-flag", "talk-react-todo", "talk-habit-tracker",
    ]
    assert batch.arms == first_reply.arms
    assert batch.pairs == first_reply.pairs
    assert (batch.repeats, batch.parallel, batch.spend_cap_usd) == (1, 2, 18.0)
    assert len(planned_runs(batch)) == 24


TODO_BUILD_ARMS = (
    Arm("none", None),
    Arm("v6.4.2", "8ca22dba9a94f28898bbce59f2537ff4d87c747d"),
    Arm("v7.0.0", "bb92a77741419a4ab5f06e711a283343f1ada0c3"),
    Arm("v7.0.1", "2ce8aa15d05bd57213e6f746f953aafb7ded7a8b"),
    Arm("v7.0.2", SUPERPOWERS_COMMIT),
)


def _first_v7_0_2_codex_folder(batch: Batch, runs_root: Path) -> Path:
    """The planned folder of the batch's first v7.0.2 session on Codex."""
    [run] = [
        run for run in planned_runs(batch)
        if run.arm.name == "v7.0.2" and run.pair == STEP2_PAIRS[0] and run.repeat == 1
    ]
    return run.folder(runs_root)


def test_todo_build_quality_compares_no_plugin_with_four_versions_on_the_build_scenario() -> None:
    batch = load_batch(ROOT / "batches" / "todo-build-quality.toml", SCENARIOS_ROOT)
    runs_root = Path("runs")

    assert [scenario.name for scenario in batch.scenarios] == ["build-react-todo"]
    assert batch.arms == TODO_BUILD_ARMS
    assert batch.pairs == STEP2_PAIRS
    assert (batch.repeats, batch.parallel, batch.spend_cap_usd) == (5, 2, 100.0)
    assert len(planned_runs(batch)) == 50
    assert _first_v7_0_2_codex_folder(batch, runs_root) == (
        runs_root / "todo-build-quality" / "build-react-todo" / "v7.0.2" / STEP2_PAIRS[0].slug
        / "01-092fd8a1ab6a6b9e-22f0b463e7a5"
    )


def test_todo_build_quality_team_compares_no_plugin_with_four_versions_on_the_team_build() -> None:
    batch = load_batch(ROOT / "batches" / "todo-build-quality-team.toml", SCENARIOS_ROOT)
    runs_root = Path("runs")

    assert [scenario.name for scenario in batch.scenarios] == ["build-react-todo-team"]
    assert batch.arms == TODO_BUILD_ARMS
    assert batch.pairs == STEP2_PAIRS
    assert (batch.repeats, batch.parallel, batch.spend_cap_usd) == (5, 2, 100.0)
    assert len(planned_runs(batch)) == 50
    # The hash names the folders of the sessions held with a user who looks.
    assert _first_v7_0_2_codex_folder(batch, runs_root) == (
        runs_root / "todo-build-quality-team" / "build-react-todo-team" / "v7.0.2"
        / STEP2_PAIRS[0].slug / "01-73736aa4c6d16d13-22f0b463e7a5"
    )


def test_every_batch_model_has_a_price() -> None:
    _, prices = load_prices(ROOT / "prices.toml")
    for path in BATCH_FILES:
        for pair in load_batch(path, SCENARIOS_ROOT).pairs:
            assert pair.model in prices, f"{path.name}: no price for {pair.model}"


def test_trigger_matrix_compares_six_pairs_across_eight_trigger_scenarios() -> None:
    batch = load_batch(ROOT / "batches" / "trigger-matrix.toml", SCENARIOS_ROOT)

    assert batch.compare == "pairs"
    assert (batch.repeats, batch.parallel, batch.spend_cap_usd) == (3, 4, 40.0)
    assert len(batch.scenarios) == 8
    assert batch.arms == (Arm("v7.0.2", SUPERPOWERS_COMMIT),)
    assert len(batch.pairs) == 6
    assert len(planned_runs(batch)) == 144


FLAGSHIP_PAIRS = (
    Pair("claude-code", "2.1.321", "claude-opus-5-5", "high"),
    Pair("codex", "0.166.0", "gpt-6.1-sol", "high"),
    Pair("agy", "1.5.13", "gemini-4-neon-high", "high"),
)


def test_model_shootout_batch_configuration() -> None:
    batch = load_batch(ROOT / "batches" / "model-shootout.toml", SCENARIOS_ROOT)
    assert batch.compare == "pairs"
    assert (batch.repeats, batch.parallel, batch.spend_cap_usd) == (3, 4, 60.0)
    assert [s.name for s in batch.scenarios] == ["fractals-build", "change-plan-open"]
    assert batch.arms == (Arm("none", None),)
    assert len(batch.pairs) == 6
    assert {p.harness for p in batch.pairs} == {"claude-code", "codex", "agy", "kimi", "pi"}
    assert len(planned_runs(batch)) == 36


def test_workflow_roi_batch_configuration() -> None:
    batch = load_batch(ROOT / "batches" / "workflow-roi.toml", SCENARIOS_ROOT)
    assert batch.compare == "arms"
    assert (batch.repeats, batch.parallel, batch.spend_cap_usd) == (5, 3, 120.0)
    assert [s.name for s in batch.scenarios] == ["fractals-build", "change-plan-open"]
    assert batch.arms == (Arm("none", None), Arm("v7.0.2", SUPERPOWERS_COMMIT))
    assert batch.pairs == FLAGSHIP_PAIRS
    assert len(planned_runs(batch)) == 60


def test_plan_fanout_batch_configuration_and_distinct_hashes() -> None:
    batch = load_batch(ROOT / "batches" / "plan-fanout.toml", SCENARIOS_ROOT)
    assert batch.compare == "arms"
    assert (batch.repeats, batch.parallel, batch.spend_cap_usd) == (3, 2, 90.0)
    assert [s.name for s in batch.scenarios] == ["fractals-fanout"]
    assert [a.name for a in batch.arms] == ["native", "sdd-sequential", "fanout-parallel"]
    assert batch.arms[0].superpowers_commit is None and batch.arms[0].opening_append
    assert batch.arms[1].superpowers_commit == SUPERPOWERS_COMMIT and "subagent-driven-development" in (batch.arms[1].opening_append or "")
    assert batch.arms[2].superpowers_commit == SUPERPOWERS_COMMIT and "dispatching-parallel-agents" in (batch.arms[2].opening_append or "")
    assert batch.pairs == FLAGSHIP_PAIRS
    runs = planned_runs(batch)
    assert len(runs) == 27
    assert len({r.scenario_folder_hash for r in runs}) == 3


def test_every_batch_pair_resolves_a_provider() -> None:
    from testbench.providers import load_providers, resolve_provider

    providers = load_providers()
    for path in BATCH_FILES:
        for pair in load_batch(path, SCENARIOS_ROOT).pairs:
            resolve_provider(pair, providers)


def test_tier_check_batch_configuration() -> None:
    batch = load_batch(ROOT / "batches" / "tier-check.toml", SCENARIOS_ROOT)
    assert batch.compare == "arms"
    assert (batch.repeats, batch.parallel, batch.spend_cap_usd) == (3, 4, 25.0)
    assert [s.name for s in batch.scenarios] == ["change-plan-open", "execute-supplied-plan"]
    assert batch.arms == (Arm("none", None), Arm("v7.0.2", SUPERPOWERS_COMMIT))
    assert batch.pairs == (
        Pair("claude-code", "2.1.321", "claude-sonnet-5-5", "medium"),
        Pair("claude-code", "2.1.321", "claude-haiku-5-5", "medium"),
        Pair("codex", "0.166.0", "gpt-6.1-terra", "medium"),
        Pair("codex", "0.166.0", "gpt-6-luna", "medium"),
    )
    assert len(planned_runs(batch)) == 48
