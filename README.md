# Testbench

Testbench compares versions of Superpowers, Superpowers against no plugin, and multiple
harness/model pairs on token use, spend, elapsed time, Turn-1 skill triggering, and output
quality. It starts coding-agent sessions (`claude-code`, `codex`, `agy`, `kimi`, or `pi`)
in Docker containers, measures every model call they make, grades what each agent left behind
with hidden checks, and prints a table that puts the arms or pairs side by side.

## What you need

- Docker, with the meter, stub, and harness images you need built.
- [`uv`](https://docs.astral.sh/uv/). It installs Python 3.12 (named in `.python-version`)
  and the development tools by itself.
- `git`.
- On Linux, the user who runs `testbench` must have uid 1001. Every container runs as uid and
  gid 1001 and writes into run folders shared with the host, and `testbench` itself reads,
  grades and, for an interrupted run, deletes those folders. Under any other uid the files the
  containers write are not yours. (Docker Desktop on macOS maps ownership, so any user works
  there.)
- For a batch whose arms name a Superpowers commit: a clone of the Superpowers repository. A
  normal checkout and a bare clone both work.
- For a batch that calls real models: a keys file (see [Keys](#keys)).

Build the images from the repository root:

```sh
docker build -f images/meter.Dockerfile -t testbench/meter:2 .
docker build -f images/stub.Dockerfile -t testbench/stub:1 images
docker build -f images/checks-go.Dockerfile -t testbench/checks-go:1 images
docker build -f images/harness.Dockerfile --build-arg HARNESS=codex --build-arg VERSION=0.166.0 -t testbench/codex:0.166.0 images
docker build -f images/harness.Dockerfile --build-arg HARNESS=claude-code --build-arg VERSION=2.1.321 -t testbench/claude-code:2.1.321 images
docker build -f images/harness.Dockerfile --build-arg HARNESS=agy --build-arg VERSION=1.5.13 -t testbench/agy:1.5.13 images
docker build -f images/harness.Dockerfile --build-arg HARNESS=kimi --build-arg VERSION=2.4.1 -t testbench/kimi:2.4.1 images
docker build -f images/harness.Dockerfile --build-arg HARNESS=pi --build-arg VERSION=1.5.2 -t testbench/pi:1.5.2 images
```

A batch uses the image `testbench/<harness>:<cli_version>`, so a pair with another CLI version
needs that image built the same way. Codex must be 0.153.0 or later.

`testbench` never fetches an image: every container starts with `--pull never`, so an image
that is not on the machine fails the run instead of being pulled by name from a public
registry. Build or pull every image a batch needs before starting it, including each
scenario's checks image (the `image` under `[checks]` in its `scenario.toml`; for
`execute-supplied-plan`, `docker pull node:22-bookworm-slim`).

## How a run works

One run is one agent session on one scenario. The agent's container holds the CLI and a copy
of the scenario's starting files. A second container, the meter, owns the network the agent's
container joins, and stands between the CLI and the provider: it holds the real API key,
forwards each call and logs its token use. The agent's container never sees a key, and of the
run folder it sees only the workspace (at `/work`) and `native/` (at `/run/native`), plus a
read-only copy of the arm's Superpowers at `/opt/superpowers`; the meter's log and the files
`testbench` writes are out of its reach. Before the session and again after a session that
completed, `testbench` checks that the CLI has exactly the arm's Superpowers, or none; a run
that fails either check is `setup_failed`. When the session ends, `testbench` records the run
in `run.json`, written last, whether the run succeeded or failed.

A provider reports a call's usage only at the end of its reply. When the CLI hangs up on a
call before the reply ends, as Codex sometimes does, the meter keeps reading the reply, for up
to a minute, to learn its usage; that rest of the reply is paid for. At the end of a session
`testbench` removes the agent's container and then stops the meter. The meter waits up to a
minute for the replies it is still reading, then cuts those still unfinished, logging them as
calls with unknown usage, so stopping a run can take up to about a minute longer. The meter
owns the network so that removing the agent leaves its connections to the provider open.

The agent and meter containers end by themselves 15 minutes after the scenario's time limit,
in case `testbench` is killed and cannot remove them. The meter then finishes its replies in
the same way, so it can end up to about a minute after that.

A scenario lives in `scenarios/<name>/`: `scenario.toml` (its time limit and how to check it),
`opening.md` (the message the agent gets), `fixture/` (the starting files) and `checks/` (the
hidden checks, which the agent never sees). The checks get the run's workspace read-only at
`/work`, so they must not write under `/work`: checks that need to change files or run the
agent's code copy what they need to a temporary folder first. Hidden-check scenarios include
`execute-supplied-plan`, `config-lexer`, `usage-billing`, `build-react-todo`,
`build-react-todo-team`, `change-plan-open`, `change-plan-spelled-out`, `fractals-build`, and
`fractals-fanout` (`fractals-*` share the offline Go oracle in `testbench/checks-go:1`).

## Conversations

A scenario with a `user.toml` is a conversation: after the opening, a user answers the agent.
`user.toml` sits outside `fixture/`, so the agent never sees it. It holds either scripted
replies or a fact sheet.

A scripted user answers the agent, in order, with the words in that file, and nothing else
chooses or changes them. Its `user.toml` holds one key, `replies`, a list of strings; it may be
empty, but no reply may be blank.

```toml
replies = ["A small one, just for me.", "Yes, that looks right."]
```

A `user.toml` without `replies` is a fact sheet (`testbench/sheet.py`), and a stand-in user
answers from it (`testbench/user.py`). The sheet holds `max_replies`, the most replies the user
gives; an optional `person`, a note for people that no model is shown; an optional
`looks_at_files` (`true` or `false`); one or more `[[fact]]`
tables, each with `id`, `says`, `about`, `kind` (`purpose` or `detail`) and `comes_out`
(`when asked or contradicted` or `when asked`); and any number of `[[preference]]` tables, each
with `id`, `about` and `says`. For each reply, a reader model picks the sheet's lines that the
agent's words since the user last spoke ask for, each with a quote from them; fixed rules decide
the kind of reply; and a writer model, shown only the opening, those quotes, the picked lines'
words and whether to say yes, words it. With `looks_at_files = true`, when the reader finds that
the agent says it has finished and the project's file names have changed since the user last
looked (or since the session began), a third model step is shown the facts that come out when
contradicted and the names of the project's files (names only; not dependencies, build output or
the agent's own papers) and names the facts those names go against. The user says those lines as
objections, once for the same evidence, and the writer is also shown the files it saw. The user
has nothing to say once it has given `max_replies` replies, or when it reads the agent as saying
it has finished and, if it looks, finds nothing new against the project. Each reply is
logged, one JSON line, to the run's `user.jsonl`, with what it cost; that spend is kept apart
from the agent's.

Whenever the agent waits for the user, the user's next reply is said. With Claude Code, a reply
answers the question menu the agent is showing, or otherwise goes in as the user's next
message. With Codex, a reply is sent as the user's next message, which joins the turn that is
running if there is one, so a question the agent asks while it goes on working is answered too.
A plan Claude Code shows for approval is approved. When the user has nothing more to say and the
agent's turn ends, the conversation is over; a question menu still waiting is told that the user
is not available to answer.

`scenario.toml` may also set a stopping point, for a scenario about what the agent does before
it builds anything:

```toml
stop_when_files_change_outside = ["docs/superpowers", ".superpowers"]
```

The session is then stopped as soon as the agent has changed or added a project file outside
the listed folders (paths relative to the workspace). The files are checked every five seconds
and again whenever the agent waits for the user, before any reply is said, so no reply goes to
an agent that has already changed the project. Each path must be inside the workspace: not
absolute, and with no `.` or `..` part. An empty list means any project file stops it.
Without the key, changed files never stop a conversation. A scenario without a `user.toml` may
not set it.

Seven conversations, the scenarios of `batches/brainstorming-hidden-intent.toml`, open with a
request that leaves out its real reason: a habit tracker that is for the user's kids, a chores
app that is about teaching money, a tool library that is about loneliness. Each sheet marks that
reason as its one `purpose` fact, so the "The user's purpose came out" row says whether the
agent drew it out. They start from an empty workspace, and three of them (`talk-offsite-talk`,
`talk-tool-library`, `talk-birthday-cake`) are not about software. They were ported from the
personas of the October 2026 brainstorming comparison, which also did two things a fact sheet
does not: answered a broad question vaguely, and read a design document before approving it.

A run's `ended`, in `run.json`, says how the session ended: `harness_exit` (the CLI exited by
itself, as a one-message run does, or a turn of a conversation failed), `user_done` (the user
had nothing more to say: the replies ran out, or a fact-sheet user reached `max_replies` or read
the agent as having finished), `stopping_point` (project files changed), `time_limit` (the time
limit covers the whole conversation), or `broke` (something went wrong before or around the
session, or the stand-in user could not reply). `turns` counts the user's messages, the opening included.

## Batch files

A batch file in `batches/` says what to run. Every combination of scenario, arm, pair and
repeat is one run. `batches/stub-smoke.toml` is a batch that spends nothing:

```toml
name = "stub-smoke"          # names the batch's folder under the runs root
repeats = 2                  # runs of each combination
parallel = 2                 # runs at once
spend_cap_usd = 1.0          # no new run starts once spend reaches this (see `run` below)
scenarios = ["execute-supplied-plan"]   # folder names under scenarios/

[[arms]]                     # one table per arm
name = "a"
# superpowers = "<40-character commit>"   # leave out for an arm with no Superpowers

[[arms]]
name = "b"

[[pairs]]                    # one table per harness and model
harness = "stub"             # stub, codex, claude-code, agy, kimi or pi
cli_version = "1"
# provider = "openrouter"    # optional (required on pi); defaults per harness in providers.toml
model = "gpt-6.1-sol"        # must have a price in prices.toml
effort = "ok"                # passed to the CLI as its reasoning effort
```

A batch may set `compare = "arms"` (default) or `compare = "pairs"` (for multi-harness
benches like `batches/trigger-matrix.toml`). An arm names Superpowers by one exact
40-character commit, `superpowers = "worktree:<path>"` (exported cleanly via `.worktree-pins.json`
and refreshed on `testbench run`), or leaves it out for no plugin, and may set `opening_prepend`,
`opening_append`, or `opening_override`. A key the format
does not define is an error, so a typo cannot silently change a run. So are two arms with one
name, and two pairs with one folder name (see [Where runs land](#where-runs-land)), since they
would share run folders.

The `stub` harness answers from a fake provider inside the agent's own container, to test the
system without spending. A batch may not mix `stub` pairs with real ones: the meter would hand
the real key to the stub's fake provider in the agent's container.

## The five commands

Run the first three from the repository root, in this order:

```sh
uv run testbench run batches/stub-smoke.toml
uv run testbench grade batches/stub-smoke.toml
uv run testbench readout batches/stub-smoke.toml
```

- `run` runs the batch's runs under its spend cap and prints a line as each finishes. Running
  it again skips runs that already have a record (their spend still counts toward the cap) and
  starts over any run that was interrupted. A run whose spend is unknown (a call's usage never
  arrived) counts toward the cap as its recorded tokens at its model's price, a floor; its
  record and the readout still say the spend is unknown. When the cap stops the batch, `run`
  says so, with the amount that counts toward the cap (floors included) and how many runs did
  not start. A run that failed has a record too, so it is not
  run again by itself: to run it again, delete that run's folder and run the batch again.
  Before any run starts, `run` refuses the batch, saying why, when a pair names an unknown
  harness or a CLI version its harness refuses (Codex before 0.153.0), or when the key a real
  pair needs is missing from the keys file, empty, or holds whitespace. A batch with a
  fact-sheet scenario is also refused when `prices.toml` has no price for the stand-in user's
  model or its key, `ANTHROPIC_API_KEY`, is missing, empty, or holds whitespace.
- `grade` runs the scenario's hidden checks against every run that has a record, in a fresh
  container with no network, unless the scenario's `[checks]` table says `network = true`,
  and with the run's workspace mounted read-only at `/work`. When a multi-turn graded scenario
  captured a `first-hand-in.tar` archive before the first user reply, `grade` also scores it
  into `grades/first_handin/`.
- `readout` writes the batch's comparison table to `<runs root>/<batch name>/readout.md` and
  prints it (`--compare arms|pairs` overrides the batch's `compare` setting). Each cell is the median over the arm's or pair's completed runs that have that value, with
  the lowest and highest in brackets; a cell that covers only N of the arm's M completed runs
  ends `, N of M runs`. It works out each completed run's spend itself, from the run's `meter.jsonl` priced
  with the repository's `prices.toml`, names that table's `id` under the title, and saves a copy
  of it as `<runs root>/<batch name>/prices.toml`. So a run that called a model with no price
  needs no rerun: add the price to `prices.toml` and run `testbench readout` again. A run whose
  spend is still unknown, because a model it called has no price in the table or a call's usage
  never arrived, is left out of the spend cell and listed under the table with the reason. The
  spend in a run's record is the spend as known when the run ended; the spend cap and `run`'s
  progress lines use that one. Its "Meter minus harness tokens" row is the meter's token total
  less the harness's own count. A call the harness hung up on is in the meter's total, read to
  the end of the reply, but may be missing from the harness's own, so it can make the meter's
  total the larger.

  Each arm is compared with the arm before it in the batch file. On the spend, token, time and
  hidden-checks rows, each cell of a later arm ends `· clear` or `· not clear`. For numbers,
  `clear` means a rank test (Mann-Whitney) on the runs' own values, not the rounded figures
  printed, finds the two arms' runs so lopsided, most of one side above most of the other,
  that a split like it would come up less than one time in twenty if the arms did not differ.
  For a yes-or-no count, such as how many runs did something, `clear` means the same with
  Fisher's exact test, and a count too gets a mark only with five runs a side or more; with
  five runs a side `clear` happens only at 0 of 5 against 4 or 5 of 5, or at 1 of 5 against 5
  of 5. So about one marked cell in twenty would be called `clear` with nothing behind it. For
  numbers, a U that ties leave between two whole numbers is moved toward the middle, and with
  many tied values the chance of a false `clear` can be a little above one in twenty. `not
  clear` means these runs cannot tell, not that nothing changed: a real difference can come
  out `not clear` when there are few runs. A cell that covers only some of an arm's runs is
  marked on those. A cell with fewer than five values, or beside a cell of the arm before with
  fewer than five, gets no mark, and a line under the table says so: five runs a side is the
  fewest the readout calls a difference on. The first arm's cells, "Runs completed / planned"
  and "Meter minus harness tokens" are never marked.
- `noise` takes the place of `readout` for a batch whose arms all hold the same thing: see
  [Measuring noise](#measuring-noise).
- `page` writes the batch's page, `<runs root>/<batch name>/page.html`, and a CSV of every
  planned run, `attempts.csv`, beside it, and prints the page's path: see
  [The page](#the-page).

Options every command takes:

| Option | Default | What it is |
| --- | --- | --- |
| `--runs-root` | `runs` | Where run folders go |
| `--scenarios-root` | `scenarios` | Where scenario folders are |

Options only `run` takes:

| Option | Default | What it is |
| --- | --- | --- |
| `--keys-file` | `$TESTBENCH_KEYS_FILE` | The keys file; needed only for real harnesses |
| `--superpowers-repo` | none | The Superpowers clone; needed when an arm names a commit |
| `--cache-root` | `.cache` | Where each commit's Superpowers files are exported, once |

## The page

```sh
uv run testbench page batches/brainstorming-first-reply.toml
```

The page is a standalone HTML file. It runs no scripts, loads nothing and links only
to places on itself. Before sharing it, [check for sensitive data](SECURITY.md#sharing-evidence)
in messages, tool arguments and paths. The page has three sections.

- the batch's name, each arm with the first 8 characters of its commit (or `no plugin`), how
  many scenarios, harnesses and completed runs it has, and the price table its spend was
  worked out with;
- the scenario to open first: the one with the most cells marked `clear` in the overview,
  counting every pair and row, the earlier in the batch file on a tie, with up to three of
  those differences;
- an overview with, for each scenario, a row per harness and model, stacked under the
  scenario's name, each holding a small table with a column per arm; every small table has the
  same columns, so an arm's figures line up down the page. `Runs completed` counts over the
  runs that have a record. Every other row counts the runs whose session ran, to its end or to
  the time limit: each yes-or-no
  observation of the first turn (from the scenario's `checks/observe.toml`), and spend, time,
  output tokens and hidden checks passed, figured as in the readout. A cell whose figures
  include sessions stopped at the limit ends `, N at the limit`. An observation read from the
  session's stream is counted only over runs that have a stream, and "Changed project files"
  only over runs that have a workspace diff. Each arm is marked against the arm before it, as
  in the readout: counts by Fisher's exact test, the rest by the rank test, with five runs a
  side needed for a mark. Only `clear` is printed, in bold; a cell with no mark may be `not
  clear` or have too few runs. A row no arm has a value for is left out;
- for each scenario, its opening message, then for each harness and model a table with a row
  per repeat and a column per arm. Each attempt shows its status when it did not complete, its
  spend, time and output tokens, `no stream` or `no diff` when the session ran and left none,
  the observations that hold, the files it changed, its turn in order (each message in full,
  each run of actions between messages folded), and its folder under the runs root. A planned
  run with no record shows `not run`.

A conversation's attempt shows the whole session in order: the user's replies appear in place,
set apart from what the agent said, and the opening is shown once, above the table. Under the
spend and time, a line such as `2 user turns · ended: the user had no more to say` says how
many messages the user sent and how the session ended. The yes-or-no observations still
describe the first turn alone, everything before the user's first reply. For a session that
went past its first turn, "Changed project files" is left out, since the workspace diff is of
the whole session, and the page says so under the scenario's opening; "Used a sub-agent" is
then read from the first turn's actions alone, not from the run's record.

A question Claude Code asks through its question menu is shown, and read, as a message: each
question, with its choices under it. A sub-agent's actions are shown as a sub-agent's, and its
words, which go to the main agent and not to the user, are left out; on Codex, the main agent
starting or ending a sub-agent shows as an action too.

`attempts.csv` has one line per planned run: what it was, its status (`not run` when it has no
record), its `turns` and `ended` from `run.json` (both empty when it has no record), its
spend, seconds, tokens by class and checks passed, each observation as `yes` or `no` (empty
when the run has none), and its folder. For a conversation with a fact-sheet user, the page's
"Facts the user gave" row and the CSV's `user_facts` count the sheet's facts the user said at
least once, preferences left out; the sheet's `[[fact]]` tables say how many there were to
give. Spend there and on the page is priced from
each run's `meter.jsonl`, as in the readout. The raw run folders, under
`<runs root>/<batch name>/`, hold everything the page is made from (see
[Where runs land](#where-runs-land)).

## Measuring noise

Two runs of the same thing differ: the model is not deterministic, and the provider's cache may
or may not hold a run's opening. To see how far, run a batch whose arms all hold the same
Superpowers commit (or all hold none), grade it, then run:

```sh
uv run testbench noise batches/<batch>.toml
```

`noise` writes `<runs root>/<batch name>/noise.md` and prints it, pricing spend and saving the
price table beside it as `readout` does. It refuses a batch whose arms differ, naming each arm
and what it holds. For each scenario and pair it pools every arm's completed runs and shows,
per row, how many runs have the value, their low, median and high, `High ÷ low`, each arm's
own median, and the mark `readout` would give the second arm against the first. Under each
table, one line says how many of the planned runs completed (the readout lists the others), and
another says in how many runs the first model call already read from the provider's cache, with
the median tokens it read in those runs.

Read `High ÷ low` as the noise floor: identical runs already spread that far, so one run of an
arm against one of another says little about a difference smaller than that factor. The figure
pools both arms, and one arm's own range is narrower. It is worked out from the low and high as
the row shows them, and is `–` when the low shows as zero. Since the arms hold the same thing, a
`clear` in the Mark column is a false alarm, which comes up in about one row in twenty, and a
little more often when many values tie.

## Where runs land

Each run gets its own folder:

```
<runs root>/<batch>/<scenario>/<arm>/<harness>-<cli_version>-<model>-<effort>/<repeat>-<scenario hash>-<commit>/
```

The last part holds the repeat number, the scenario's content hash and the first 12
characters of the arm's commit (`none` for no Superpowers), so changing a scenario's opening,
fixture or `scenario.toml`, or an arm, gives new folders rather than reusing old ones. The
hash leaves out the `checks/` folder, since the agent never sees the checks: after changing a
check there, run `testbench grade` again to regrade the same runs, without running any agent
again. The `[checks]` table in `scenario.toml` (the checks image and command) is in the hash,
so changing it starts a new set of runs.

`readout` saves the price table its spend was worked out with at
`<runs root>/<batch>/prices.toml`, beside `readout.md`. In a run folder (a run that failed early
may lack some of these, but always has `run.json` and `meter.jsonl`):

| Path | What it is |
| --- | --- |
| `run.json` | The run's record: status, times, tokens by class, spend as known when the run ended |
| `meter.jsonl` | One line per model call, as the meter saw it; a call the CLI hung up on has the error `caller closed the connection before the reply ended` and the usage the meter read after |
| `harness.stdout`, `harness.stderr` | The CLI's own output |
| `native/` | The CLI's own session files; with `workspace/`, the only part of the run folder the agent can see |
| `transcript.md` | The session, readable |
| `workspace/`, `workspace.diff` | What the agent left, and its change from the starting files |
| `grades/checks/`, `preview.txt` | The hidden checks' result (`grades/first_handin/` for first hand-in, optional `preview.txt` capped at 64 KiB for collapsible HTML preview) |

## Keys

A real harness needs a keys file: plain `NAME=value` lines. `export` in front of a line,
quotes around a value, blank lines and `#` comments are all allowed. The names it uses (per `providers.toml`) are:

- `OPENAI_API_KEY` (or `CODEX_API_KEY`), for OpenAI / Codex pairs;
- `ANTHROPIC_API_KEY`, for Anthropic / Claude Code pairs, and for a stand-in user who answers
  from a fact sheet, so a non-Anthropic batch with a fact-sheet scenario needs it too;
- `GEMINI_API_KEY`, for Gemini / `agy` pairs;
- `KIMI_MODEL_API_KEY`, for Kimi pairs;
- `OPENROUTER_API_KEY`, `ZHIPU_API_KEY`, `DEEPSEEK_API_KEY`, for direct or OpenRouter `pi` /
  open-weight routes.

Keep the file outside the repository. A key a pair needs goes to the meter's container, as an
environment variable passed by name. The stand-in user's key stays in the `testbench` process,
which calls the provider with it. No key enters the agent's container, and none is printed,
logged or put on a command line. A stub-only batch needs no keys file.

## Running on a remote Linux host

You can also run batches over SSH on a dedicated Linux host whose runner user has uid 1001,
may use Docker, and has `tmux`, `rsync`, `git`, and `uv` installed. Keep real hostnames,
account identifiers, SSH configs, and credential paths in your private environment or ops
runbook rather than committing them to this repository.

The remote helper scripts read their target and paths from environment variables:

| Variable | Default | What it is |
| --- | --- | --- |
| `APPLIANCE_TARGET` | *(required)* | SSH destination, e.g. `runner@eval-host` |
| `APPLIANCE_KEYS_FILE` | *(required for `appliance-run.sh`)* | Remote path to the keys file |
| `APPLIANCE_ROOT` | `/srv/eval` | Parent directory on the host holding the three folders below |
| `APPLIANCE_UV` | `~/.local/bin/uv` | Path to `uv` on the remote host |

The scripts write only under these three folders inside `$APPLIANCE_ROOT`:

| Folder | What it holds |
| --- | --- |
| `$APPLIANCE_ROOT/testbench` | This repository, copied by `scripts/appliance-sync.sh` |
| `$APPLIANCE_ROOT/testbench-runs` | Run folders, readouts and one log per batch |
| `$APPLIANCE_ROOT/testbench-cache` | A bare clone of Superpowers (`superpowers.git`) and exported commits |

To run a batch on the remote host:

1. Copy the repository over. This leaves out `.git`, local runs, caches, editor files and key
   files (`.env*`, `*.env`), and keeps the remote host's own `.venv`. Step 3 does this itself
   too, so run it by hand only when you need the files there before starting a batch, such as
   for building images:

   ```sh
   scripts/appliance-sync.sh
   ```

2. If the images are missing, a file under `images/` changed, or `testbench/meter_proxy.py`
   changed (it is copied into the meter image), build them there with the commands in
   [What you need](#what-you-need), from `$APPLIANCE_ROOT/testbench`.

3. Start the batch, giving the batch file's name without `.toml`:

   ```sh
   scripts/appliance-run.sh stub-smoke
   ```

   This checks that `batches/stub-smoke.toml` exists locally, validates any `arms[].superpowers`
   entries using `.venv/bin/python3` (or Python 3.11+ `python3` on `PATH`), verifies those
   commits exist in `$TESTBENCH_SUPERPOWERS_REPO` (defaulting to `../superpowers` beside this
   repository), and checks that no tmux session named `tb-stub-smoke` exists on the host
   (tmux turns dots in a session name into underscores), refusing before it copies anything if one
   does, so a running batch's files are never rewritten. It then runs `scripts/appliance-sync.sh`
   so the host has the same batch file and code, pushes any required Superpowers commits to
   `$APPLIANCE_ROOT/testbench-cache/superpowers.git` under `refs/testbench/<sha>`, and starts a
   detached tmux session of that name, checking again that none exists. The session runs
   `testbench run`, then `grade`, then `readout`, then `page`, each only if the one before
   succeeded, using the host's runs folder, keys file, Superpowers clone and cache.

4. Watch it, and read the result:

   ```sh
   ssh "$APPLIANCE_TARGET" "tail -f ${APPLIANCE_ROOT:-/srv/eval}/testbench-runs/stub-smoke.log"
   ssh "$APPLIANCE_TARGET" "cat ${APPLIANCE_ROOT:-/srv/eval}/testbench-runs/stub-smoke/readout.md"
   ```

5. To stop a batch early, do both of these. Killing the tmux session stops `testbench`, but
   not its agents: an agent left running keeps calling models, and spending, until it
   finishes or its container's time runs out (15 minutes after the scenario's time limit).

   ```sh
   ssh "$APPLIANCE_TARGET" "tmux kill-session -t '=tb-stub-smoke'"
   ```

   Then remove that batch's containers, stopped ones included: a meter that has ended itself
   is a stopped container that still holds its key until it is removed. Each `tb-`
   container's mounts name its run folder, so list them all (`docker ps -a`) and remove those
   whose folders are under the batch's folder, `$APPLIANCE_ROOT/testbench-runs/stub-smoke/`:

   ```sh
   ssh "$APPLIANCE_TARGET"
   docker inspect --format '{{.Name}} {{range .Mounts}}{{.Source}} {{end}}' $(docker ps -aq --filter name=^tb-)
   docker rm -f <name> ...
   ```

   Running the batch again later starts the interrupted runs over (see
   [Containers left behind](#containers-left-behind)).

To run the tests there, against the bare clone, when no batch is running there (see
[Tests](#tests)):

```sh
ssh "$APPLIANCE_TARGET" "cd ${APPLIANCE_ROOT:-/srv/eval}/testbench && TESTBENCH_SUPERPOWERS_REPO=${APPLIANCE_ROOT:-/srv/eval}/testbench-cache/superpowers.git ${APPLIANCE_UV:-~/.local/bin/uv} run pytest -q"
```

## Containers left behind

`testbench` removes its containers when a run ends, even when the run fails. If the process
is killed hard (or its tmux session is), containers can be left running, and an agent left
running keeps calling models, and spending, until it finishes or its container ends itself
15 minutes after the scenario's time limit. Remove them at once. Every container this
system starts has a name beginning `tb-`: `tb-<id>-agent` and `tb-<id>-meter` for a session,
`tb-once-<id>` for a one-off step such as grading. To find and remove them:

```sh
docker ps -a --filter name=^tb- --format '{{.Names}}'
docker rm -f <name> ...
```

Read the list before removing anything, especially on a shared Docker host. Then run the
batch again: the interrupted runs start over.

## Tests

For the checks you can run without Docker or API keys, see [Contributing](CONTRIBUTING.md).
Please [report security issues privately](SECURITY.md).

To run the full suite, including the Docker tests, use the following command.

```sh
uv run pytest
```

Tests marked `docker` need a running Docker daemon and the images above. The suite expects
no `tb-` container to exist on the machine, so do not run it where a batch is running (on a
shared host, wait until no batch is running). The tests that
install Superpowers into a real CLI look for a Superpowers clone at `../superpowers`, or at
the path in `TESTBENCH_SUPERPOWERS_REPO`, and are skipped when there is none.

## Other things here

| Path | What it is |
| --- | --- |
| [`reports/`](reports/) and `research_notes/` | A survey of eval frameworks, with its research notes |

## Local skill pressure tests

For small interactive wording experiments with Rex, see [local skill pressure tests](skill-tests/README.md).
