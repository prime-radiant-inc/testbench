"""A stand-in harness for testing a run end to end without a real CLI or model.

Its image holds `stub-agent`, which makes one model call through the meter, and
`stub-upstream`, a fake provider on 127.0.0.1:9999 inside the same container. The pair's
`effort` field picks a mode: `crash`, `hang` (the agent waits in a call the provider never
finishes), `hang-slow` (the agent waits in a call the provider finishes about three seconds
in), `cut` (the agent hangs up on a call the provider finishes later), or `commit` (the agent
commits its output).
"""

from pathlib import Path

from testbench.batch import Arm, Pair
from testbench.conversation import Channel
from testbench.docker import STUB_IMAGE, exec_in
from testbench.harness import Event, NativeUsage, SetupFailed
from testbench.harness.common import METER_URL

STUB_UPSTREAM = "http://127.0.0.1:9999"
STUB_MODES = ("crash", "hang", "hang-slow", "cut", "commit")
UPSTREAM_START_TIMEOUT_S = 10

# Start the fake provider in the background, then wait until it accepts connections.
START_UPSTREAM_SCRIPT = (
    "nohup stub-upstream >/dev/null 2>&1 & "
    "for _ in $(seq 50); do "
    "(exec 3<>/dev/tcp/127.0.0.1/9999) 2>/dev/null && exit 0; sleep 0.1; "
    "done; exit 1"
)


class StubHarness:
    name = "stub"
    provider = "openai"
    upstream = STUB_UPSTREAM
    marks_subagents = False

    def image(self, pair: Pair) -> str:
        return STUB_IMAGE

    def env(self, pair: Pair) -> dict[str, str]:
        env = {"STUB_PROXY_URL": METER_URL, "OPENAI_API_KEY": "placeholder"}
        if pair.effort in STUB_MODES:
            env["STUB_MODE"] = pair.effort
        return env

    def install_arm(self, container: str, arm: Arm) -> None:
        script = ["bash", "-c", START_UPSTREAM_SCRIPT]
        if exec_in(container, script, timeout=UPSTREAM_START_TIMEOUT_S)[0] != 0:
            raise SetupFailed("stub-upstream did not start listening on port 9999")

    def check_arm(self, container: str, arm: Arm) -> None:
        pass

    def start_argv(self, pair: Pair, arm: Arm, opening: str) -> list[str]:
        return ["stub-agent"]

    def channel(self, pair: Pair, arm: Arm, run_folder: Path | None = None) -> Channel:
        raise SetupFailed("the stub harness holds no conversations")

    def native_usage(self, run_folder: Path) -> NativeUsage | None:
        return None

    def transcript_markdown(self, run_folder: Path) -> str:
        return "# Transcript\n\nThe stub harness keeps no transcript.\n"

    def events(self, run_folder: Path) -> list[Event]:
        return []
