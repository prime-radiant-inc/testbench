# Anthropic first-party tooling for evaluating Claude Code plugins and skills

Research date: 2026-11-09. Local Claude Code build inspected: 2.1.321 (`claude --version`).

Method: fetched the Claude Code docs index (https://code.claude.com/docs/llms.txt) and the pages cited below. Local checks were limited to `--help` output. No evals were run and no model calls were made.

Conventions:
- **Documented**: stated on a cited page.
- **Not documented**: the pages read do not say. Treat as unknown, not as "no".
- **Conflict**: two sources disagree. Both are reported.
- **Inference**: my reasoning from documented behavior, not stated by Anthropic.

Note on the embedded offline reference: it describes `claude plugin eval` as having no public docs page yet. The docs index does list a page for it (https://code.claude.com/docs/en/plugin-evals.md), and this page resolved. Version thresholds in the offline reference (for example `--json` v1 from 2.1.210) differ from the docs (2.1.269 minimum). This file uses the docs values.

---

## Coverage at a glance

| Team need | Covered as it stands? | Where |
|---|---|---|
| Plugin vs no plugin | Yes, built in (two-arm run, reports delta) | plugin eval |
| Version A vs version B of the plugin | No built-in path for plugin eval. skill-creator has a blind A/B for skills (separate tool) | plugin eval; skill-creator |
| Repeated runs | Yes (1 to 50 runs per case per arm) | plugin eval |
| Parallel runs | Yes within one invocation (`-j`, 1 to 8). Each is a full `claude` child sharing one rate limit | plugin eval |
| Output quality | Yes, with deterministic graders and LLM judges. LLM judges are noisy on long output (docs' own advice) | plugin eval |
| Dollar spend | Partial. List-price estimate per case and per suite; per-run cost is not in the eval result. Estimates only | plugin eval; SDK; OTEL |
| Elapsed time | Partial. Wall-clock per suite; per-run duration is not in the eval result. SDK result has `duration_ms` | plugin eval; SDK |
| Tokens (per run, including sub-agents) | Not in plugin eval output. Available via SDK `usage` / `modelUsage` and OTEL | SDK; OTEL |
| Multi-turn with a simulated user | Not in plugin eval (single prompt per run; transcript replay adds one next turn). Possible with the Agent SDK | SDK |
| Answering AskUserQuestion / permission prompts from code | Not in plugin eval. Yes in the Agent SDK (`canUseTool`) | SDK |
| Run-to-run spread in the comparison | Partial. Per-run verdicts are shown; no variance statistic is documented for plugin eval. skill-creator's benchmark reports mean and stddev | plugin eval; skill-creator |
| Other harnesses (Codex CLI, Kimi Code, OpenCode, Pi) | No. Plugin eval drives Claude Code only | plugin eval |

---

## 1. `claude plugin eval`

### 1.1 What it is and when it shipped

- Documented: "The `claude plugin eval` shell command runs your plugin against a suite of test cases and scores the results." Cases are "a realistic prompt plus one or more graders." https://code.claude.com/docs/en/plugin-evals.md
- Documented: requires Claude Code v2.1.269 or later. Also requires git 2.31 or later if git is installed. Same page.
- Documented: the CLI reference lists `plugin eval` and `plugin eval init`, with "Requires Claude Code v2.1.269 or later." https://code.claude.com/docs/en/plugins/cli-reference.md
- Not documented: the launch date, and the release that introduced the command. The What's New pages for weeks 16 and 21 of 2026 do not mention it. The changelog (https://code.claude.com/docs/en/changelog.md) has an entry for 2.1.319 (2026-11-06) with a plugin-eval bug fix. I could not read far enough back to find the introducing entry.
- Local build: `claude plugin eval --help` prints usage, so the command exists in 2.1.321.
- Availability: the docs page does not describe a gate, early access, or kill switch. The offline reference says it is generally available with a server-side kill switch. I did not verify the kill switch behavior from public docs.

### 1.2 Suite format and location

Documented on https://code.claude.com/docs/en/plugin-evals.md (sections "Write and refine cases", "Eval suite reference").

- Location: `evals/` inside the plugin root by default. Override with `--eval-dir <dir>` (flag) or `"experimental": {"evals": "<dir>"}` in `plugin.json`. Flag beats manifest beats `evals/`.
- Layout:
  ```
  evals/
    <case>/
      prompt.md          # frontmatter: case and run fields; body: the prompt
      case.yaml          # optional; needed for context.* fields
      graders/<name>.md  # one grader per file; frontmatter: type + options; body: rubric/pattern
      mocks/             # optional, per-case MCP mocks
    mocks/               # optional, suite-wide MCP mocks
    results/<timestamp>/ # written by runs: aggregate-result.json, report.html, mock-recordings/
  ```
- A directory is a case if it holds `prompt.md` or `case.yaml`. A case with no grader fails to load.
- `prompt.md` frontmatter (documented table): `schema_version` (default "1.1"), `name`, `description`, `tags`, `plugins` (default: nearest enclosing plugin; `plugins: ["../.."]` to override), `runs` (default 3, range 1 to 50), `expected_outcome`, `model` (default: child session default), `max_turns` (default 10, up to 200), `timeout_seconds` (default 300, up to 3600), `allowed_tools`, `append_system_prompt`, `env` (keys must match `EVAL_[A-Z0-9_]*`). Unknown keys are errors.
- `case.yaml` (requires `schema_version: "1.1"` and `name`) adds `context.scaffold_script`, `context.history_file` (a `.jsonl` transcript; the case prompt becomes the next user turn), `context.add_dirs`, and `execution.prompt`.
- Prompt body is sent verbatim. `@path` mentions are not expanded.
- Each run starts in an empty working directory. Setup must come from the prompt or a scaffold script (which runs only with `--scaffold`).

### 1.3 How a suite runs

**What is launched.** Documented: "For each run of a case, Claude Code starts a fresh, isolated non-interactive session with only your plugin loaded, sends the prompt, and lets Claude work until it finishes or hits the case's turn or time limit." Each run is a `claude -p` child process. https://code.claude.com/docs/en/plugin-evals.md ("What happens in a run", "How runs are isolated").

**Isolation.** Documented:
- Temporary home directory, working directory, and Claude Code configuration per run.
- Not loaded: user settings, user hooks, CLAUDE.md files, personal MCP servers, other plugins, memory, and project-level `.claude/` or `.mcp.json`.
- Shell environment: only an allowlist reaches the run (basics such as `PATH` and locale, proxy and certificate settings, provider-selection and auth variables, most `ANTHROPIC_*` and `CLAUDE_CODE_*` configuration) plus `EVAL_*` variables. The allowlist as written does not list `OTEL_*` variables.
- Managed settings on the machine still apply inside a run.
- Artifact tool is off in runs.
- Tools: the run allows only read-only tools (Read, Glob, Grep, NotebookRead, Skill, AskUserQuestion, Agent, TodoWrite, and task tools) plus what the case lists in `allowed_tools` and what `--allow-tools` grants. Bash, Write, Edit, WebFetch, WebSearch, and MCP tools need a grant. Bash runs under the OS sandbox (bubblewrap and socat required on Linux; WSL2 required on Windows for shell-granting suites).
- Not a security boundary. Plugin hooks and real MCP servers run outside the agent sandbox. Documented: "When the plugin includes hooks you didn't write... treat its scores as advisory unless you ran it in an isolated environment."
- Network: not blocked outside shell commands.

**Model and settings.** Documented on the command options table:
- `--model`: "Each case's `model`, else `ANTHROPIC_MODEL` if set, else Claude Code's default."
- Conflict: the offline reference says `ANTHROPIC_MODEL` is not inherited. The docs table says it is used if set. Pin `--model` explicitly to avoid ambiguity.
- `--judge-model`: the docs say the default is "the model Claude Code uses for background tasks." The CLI help says "default: haiku." Conflict. Pin it explicitly.
- No documented setting for effort level, `--max-budget-usd` per run, or `--bare` for the child. Not documented whether the child uses `--bare`.

**Is the plugin installed the way a user would have it?** Partly.
- Path target (e.g. `.`): the plugin is loaded from its source directory, "the same trust decision as `claude --plugin-dir`" (https://code.claude.com/docs/en/plugin-evals.md, "What a run can access").
- Installed target (`name` or `name@marketplace`, or `name@skills-dir`): "read in place or from the installed copy" (https://code.claude.com/docs/en/plugins/loading.md, "In-place and copied plugins").
- Either way, the rest of the user's environment is absent (see isolation). So this measures the plugin in a clean environment, not in a user's full setup.

**Trust.** The first run against an untrusted plugin directory asks `Trust this plugin directory?`. Under `--json`, in CI, or without a TTY it is refused unless `--trust-plugin` is passed.

### 1.4 What it measures and reports

**Scoring.** Documented: a run's score is the fraction of its graders that passed (weighted if weights are set). The case score is the mean over its runs. A case passes when its with-arm score meets `--threshold` (default 1.0). Source: https://code.claude.com/docs/en/plugin-evals.md ("How a case is scored").

**Outputs.** Documented:
- Stdout: a summary table with columns `CASE`, `WITH`, `W/OUT`, `Δ`, `RUNS`, `COST`, `NOTES`, plus a totals line such as `1 case(s) · mean Δ +0.67 · 74s · $0.41`. Single-arm runs show `SCORE` and `PASS%` instead.
- Stderr: per-run progress lines with each grader's verdict.
- Files: `<eval dir>/results/<timestamp>/aggregate-result.json` and `report.html`. Published to claude.ai privately when the account supports it (`Published: <url>`). `--no-publish` keeps it local. Never available on Bedrock, Vertex, Foundry, or API-key auth.
- `--json [path]` prints or writes the same result document, quietly.
- `--report <path>` writes the HTML report elsewhere. `--output-dir` moves both files.

**JSON result (`schemaVersion: 1`, camelCase, additive).** Documented fields (https://code.claude.com/docs/en/plugin-evals.md, "JSON result"):
- `partial`, `partialReason` (`cost_ceiling`, `interrupted`, `auth_failed`)
- `aggregates.overallScore`, `aggregates.casesPassed`, `aggregates.casesTotal`, `aggregates.meanDelta`
- `cases[].name`, `cases[].aggregates.score`, `cases[].aggregates.delta`
- `cases[].arms.with[].error`, `cases[].arms.with[].aborted` (`server`, `tool`, `reason`), `cases[].arms.with[].skippedPaidGraders`
- `costUsd`, `durationSeconds`, `claudeVersion`
- The document also carries "the suite configuration, every grader definition, and per-run grader results with explanations and evidence."

**Tokens, cost, duration, sub-agent usage.**
- Cost: a list-price estimate, "including judge calls." Shown per case (`COST`) and per suite (`costUsd`). Documented as "a list-price estimate of those calls."
- Duration: wall-clock for the suite (`durationSeconds`). Per-run duration: not documented in the result table. Runs can record `timed out after 300s` as an error.
- Tokens: not documented anywhere on the eval pages I read. No input/output/cache token fields are listed.
- Sub-agent usage: not documented for plugin eval. The `Agent` tool is allowed by default in runs, so sub-agents can occur; the docs do not say how their cost or tokens are attributed.
- The HTML report shows per-run grader verdicts and judge votes; it is not documented as showing token or time breakdowns.

**Transcripts.** Not documented as saved. `--keep-temp` "preserves scaffold dirs for debugging" and `--verbose` logs per-message trace events to the debug log. The trace is available to graders (`target: trace`).

### 1.5 Comparisons

- **Plugin vs no plugin: documented.** Two arms: with-arm (plugin loaded) and without-arm (no plugin). Reports `WITH`, `W/OUT`, `Δ`. Control with `--ablation none|with-without`. Source: https://code.claude.com/docs/en/plugin-evals.md ("Score against the no-plugin baseline").
- **Skill-fired graders are excluded from the score in two-arm runs.** `tool_used` with `tool: Skill` is reported as an indicator. Set `arm: both` to score a grader in both arms.
- **Transcript-resume cases default to one arm** when the target is a path. Use `--ablation with-without` to force a comparison.
- **Version A vs version B of the same plugin: not documented for plugin eval.** The only arms are with-plugin and without-plugin. Inference: you could point two invocations at two plugin directories and diff the two `aggregate-result.json` files, but this is not a documented workflow and I have not verified it.

### 1.6 Repeats, parallelism, multi-turn, simulated user

- **Repeated trials: documented.** `--runs <n>` overrides the per-case `runs` (default 3, max 50 per the frontmatter table).
- **Parallel runs: documented.** `-j` / `--concurrency <n>`, range 1 to 8, default 1. "Results keep case order." Runs share one rate limit. https://code.claude.com/docs/en/plugin-evals.md ("Command options")
- **Multi-turn within a run: not documented.** A run sends one prompt. Claude may take many tool turns (`max_turns`), but there is no documented multi-message conversation.
- **Continuing a transcript: documented, one turn.** `context.history_file` replays a `.jsonl` transcript and the case prompt becomes the next user turn.
- **Simulated user: not documented.** `type: agent` mocks let a judge model play an MCP server, not a user. The docs describe no user-simulator.

### 1.7 Grading

Documented on https://code.claude.com/docs/en/plugin-evals.md ("Choose and weight graders", "Grader types", "What a grader can look at"):

| Type | Options | Passes when |
|---|---|---|
| `regex` | `pattern`, `flags`, `match` (`contains`, `not_contains`, `count:N`), `target` | JavaScript regex found in target |
| `tool_used` | `tool`, `input_match`, `min` (default 1), `max` | Call count within range |
| `tool_order` | `before`, `after` | First `before` precedes first `after` |
| `file_exists` | `path` (glob), `exists` | A file the run created matches |
| `llm` | `criteria`, `focus` | Judge votes PASS on at least 2 of 3 |
| `baseline` | `baseline_file` (a `.jsonl`), `criteria` | Judge finds the run at least as good as the reference transcript |

- Targets / focus: `last_message` (default), `trace` (JSON per line; the judge sees the first and last 12 messages), `files` (paths created, not contents), `{source: file, path}` (contents of one produced file; PNG/JPEG/GIF/WebP shown to the judge as images; other binaries refused), `mock_calls`.
- Docs advise: deterministic graders for long artifacts; keep `llm` for short outputs; pair a result grader with a steps grader (`tool_used`/`tool_order`).
- No custom-code graders: "There are no custom-code graders."
- Judge: `llm` and `baseline` graders call a model and add to cost.

### 1.8 CI

Documented (https://code.claude.com/docs/en/plugin-evals.md, "Run evals in CI"):
- Example:
  ```
  claude plugin eval . --trust-plugin --json results.json --threshold 0.8 \
    --model claude-sonnet-5 --judge-model claude-haiku-4-5 --no-publish --max-cost-usd 20
  ```
  (The model IDs are the docs' example values; confirm they are available to you.)
- Exit codes: 0 pass; 1 below threshold, load error, no cases, run could not start, API-error run, untrusted directory without `--trust-plugin`, invalid option, or `--json` could not be written; 2 partial (cost ceiling hit, or credential rejected at or before the first run; `results.json` still written with `partial: true`); 130 interrupted; 143 terminated.
- The with-minus-without delta never changes the exit code.
- CI needs Claude Code installed and credentials in the environment. `claude plugin eval init` needs a TTY; use `init --bare <name>` in CI.
- Documented cautions: a run that ends on an API error scores 0 and forces exit 1; rate and usage limits cause this; `--max-cost-usd` is checked before each run, so overrun is bounded by runs in flight.

### 1.9 Documented limits

From the docs pages cited above:
- Every run and every judge call is a real model call on the user's account.
- Cost figures are list-price estimates.
- Judge verdicts vary between runs; LLM graders are noisier on long input.
- Runs per case 1 to 50; turns up to 200; timeout up to 3600 s; concurrency 1 to 8.
- Only `EVAL_*` env keys; other env keys fail the run.
- Bash grants require the sandbox; native Windows has no backend.
- Artifact tool disabled; a skill that publishes an artifact can be graded only up to that step.
- Agent mocks share a call budget of 4 times `max_turns`.
- Agent-mock answers are recorded and replayable (`mocks/.replay/`), so mock outputs can be frozen.
- A "passing suite is not a security vetting."
- Not documented: per-run tokens, per-run cost, per-run duration, sub-agent accounting, transcript export, simulated users, version-vs-version comparison, statistical spread, other harnesses.

---

## 2. `/skill-doctor`

Sources: https://code.claude.com/docs/en/skills.md ("Find unused skills"); https://code.claude.com/docs/en/plugins/measure.md ("Find skills that never run", "Not used recently in /plugin").

- Documented purpose: "to see what each of your skills costs and how often it gets used, so you can decide which ones to turn off."
- What it covers: skills in the session's listing, excluding bundled and enterprise skills. It flags listed skills that have never been invoked, says where to turn them off (highest context cost first), and lists plugins not used recently.
- Where it shows: interactive sessions open it in the `/plugin` manager's **Stats** tab. With `-p`, it prints as text.
- Requirements: Claude Code v2.1.252 or later. Not available in sessions that skip feature-flag fetching. Over Remote Control it replies that skill usage reports are not available on that connection.
- Basis: usage recorded on the machine of each user who installed the plugin. Claude Code does not report usage back to the plugin author (measure.md).
- Not documented on the pages I read: the time window for invocation counts, the unit of listing cost, and sample output. The "7-day" window mentioned in the offline reference is not on the public page I read.
- Related `/plugin` signal: a plugin moves to "Not used recently" after at least 14 days and 10 sessions unused (measure.md). This does not apply to plugins loaded with `--plugin-dir` or from a skills directory.
- Relation to `claude plugin eval`: different questions. `/skill-doctor` reports per-user usage and always-on context cost. Plugin eval reports behavior on fixed prompts. The docs suggest checking triggering with a `tool_used: Skill` grader after trimming descriptions (measure.md).
- Static cost, pre-usage: `claude plugin details <name>` prints a "Projected token cost" with "Always-on" and "On-invoke" estimates per component. The docs say these are estimates. https://code.claude.com/docs/en/plugins/measure.md
- `claude plugin validate <path>` checks structure, not behavior. https://code.claude.com/docs/en/plugins/cli-reference.md

---

## 3. skill-creator eval workflow

The skill-creator is a plugin in the official marketplace, not a core CLI feature. Its docs entry is https://code.claude.com/docs/en/skills.md ("Evaluate and iterate on a skill"). Its implementation details come from its SKILL.md: https://raw.githubusercontent.com/anthropics/claude-plugins-official/main/plugins/skill-creator/skills/skill-creator/SKILL.md (source repo: https://github.com/anthropics/claude-plugins-official/tree/main/plugins/skill-creator). The SKILL.md references `references/schemas.md`, `agents/grader.md`, `agents/comparator.md`, `agents/analyzer.md`, and `eval-viewer/generate_review.py`. I did not read those files.

Documented on skills.md:
- Installed with `/plugin install skill-creator@claude-plugins-official`.
- Test cases stored in `evals/evals.json` inside the skill directory.
- "Isolated runs: spawns a subagent per test case so each run starts with a clean context, and records token count and duration."
- Grading: pass or fail with evidence per assertion, written to `grading.json`.
- Benchmark: aggregates pass rate, time, and tokens for with-skill vs without-skill into `benchmark.json`.
- Version comparison: "runs a blind A/B between two versions of the skill."
- Description tuning: generates should-trigger and should-not-trigger prompts, measures hit rate, and proposes description edits.
- Review viewer: an HTML report for inspection and feedback.
- The skills page notes that for a skill shipped in a plugin, `skillOverrides` does not apply, and recommends `claude plugin eval` for the no-plugin baseline.
- The skills page and plugin-evals page both say the two formats (`evals/evals.json` and plugin eval's case folders) are not interchangeable.

From SKILL.md (raw GitHub, not the docs site):
- Workflow: write `evals/evals.json` with `skill_name` and `evals[]` (`id`, `prompt`, `expected_output`, `files`); add `assertions` later.
- Launch: with-skill run (skill path, prompt, inputs, output to `with_skill/outputs/`); baseline new skill (no skill path, output to `without_skill/outputs/`); baseline existing skill (copy skill to `<workspace>/skill-snapshot/`, output to `old_skill/outputs/`).
- Per-run data: `timing.json` in each run directory with `total_tokens`, `duration_ms`, `total_duration_seconds`. Source: the subagent task notification, "not stored anywhere else, so save them immediately."
- Grading: `grading.json` with an `expectations` array of `text`, `passed`, `evidence`.
- Aggregation: `python -m scripts.aggregate_benchmark <workspace>/iteration-N --skill-name <name>` produces `benchmark.json` and `benchmark.md`. The benchmark reports mean ± stddev and delta per configuration.
- Viewer: `eval-viewer/generate_review.py` with `--skill-name`, `--benchmark`, optional `--previous-workspace`, and `--static <output_path>` for headless environments.
- Description optimization: about 20 trigger queries; `python -m scripts.run_loop` with `--max-iterations 5`.

Caveats:
- Token and duration figures come from subagent task notifications. Whether they match the API usage fields is not documented.
- The isolation is subagent-level. The docs do not describe a `claude -p`-style isolated home or configuration for these runs.
- Whether a plugin's other skills or hooks load during skill-creator runs is not documented.

---

## 4. Other first-party pieces

### 4.1 Headless mode (`claude -p`)

Source: https://code.claude.com/docs/en/headless.md, and https://code.claude.com/docs/en/agent-sdk/cost-tracking.md.

- Output formats (`--output-format`): `text` (default), `json` ("structured JSON with result, session ID, and metadata"), `stream-json` (newline-delimited events). `stream-json` needs `--verbose`; `--include-partial-messages` adds token deltas.
- JSON result: the headless page says it "includes `total_cost_usd` and a per-model cost breakdown." The TypeScript SDK's `SDKResultMessage` type (https://code.claude.com/docs/en/agent-sdk/typescript.md) lists the result fields below. The headless page does not list the raw CLI JSON keys one by one, and I did not verify the raw CLI keys locally (that would need a model call). Treat the field names as the SDK names, and confirm them with one test run of your own.
  - Success subtype: `subtype: "success"`, `result`, `is_error`, `api_error_status`, `num_turns`, `duration_ms`, `duration_api_ms`, `session_id`, `stop_reason`, `total_cost_usd`, `usage`, `modelUsage`, `permission_denials`, `structured_output` (when `--json-schema` is used), `uuid`.
  - Error subtypes: `error_max_turns`, `error_during_execution`, `error_max_budget_usd`, `error_max_structured_output_retries`. These carry `errors[]`.
- `usage` covers only the main agent loop. Documented: "excludes subagent and other nested or auxiliary model calls."
- `total_cost_usd` includes subagent requests. `modelUsage` (per model) includes subagents, compaction, and other internal calls. Documented in cost-tracking: "Use `modelUsage`... for whole-tree token accounting; the `usage` field undercounts as soon as nesting occurs."
- `modelUsage` entries, as used in the docs' example: `costUSD`, `inputTokens`, `outputTokens`, `cacheReadInputTokens`, `cacheCreationInputTokens`; `costBasis` (v2.1.246+). The entry type itself was not on the page I read.
- Per-step usage: assistant messages carry `message.usage` and `message.id`. Parallel tool calls share an `id`, so deduplicate by id. Per-step `output_tokens` is a placeholder; read output totals from the result.
- Sub-agent messages in stream-json carry `parent_tool_use_id`. `--forward-subagent-text` forwards their text and thinking.
- Cost figures are client-side estimates from a bundled price table: "not authoritative billing data." Documented on cost-tracking.
- Caps: `--max-budget-usd` (print mode only) stops when the estimate reaches the cap, and "can pass this value." `--max-turns` is not in the local `claude --help` for 2.1.321, and the headless page does not mention it. The SDK option is `maxTurns` / `max_turns`.
- Termination: exit 0 on success, non-zero on failure. SIGTERM exits 143; SIGINT ends the turn.
- `--bare` skips hooks, plugin discovery, MCP servers, CLAUDE.md, auto memory, and more. Hooks from `--plugin-dir` plugins do not run in bare mode. Use it only for scripted runs that do not need hooks.

### 4.2 Agent SDK: multi-turn, streaming, sessions

Sources: https://code.claude.com/docs/en/agent-sdk/typescript.md, https://code.claude.com/docs/en/agent-sdk/python.md, https://code.claude.com/docs/en/agent-sdk/cost-tracking.md.

- Single call: `query({prompt, options})` (TypeScript) or `query(prompt=..., options=ClaudeAgentOptions(...))` (Python).
- Multi-turn: pass an `AsyncIterable<SDKUserMessage>` as the prompt (TypeScript), or use `streamInput(stream)` on the query object. Python: `ClaudeSDKClient` with `query()` and `receive_response()`. Documented: "one `query()` call carries multiple user turns and each turn emits its own `result` message."
- Query methods (TypeScript): `streamInput`, `interrupt`, `setPermissionMode`, `setModel`, `close`. Python `ClaudeSDKClient`: `query`, `receive_response`, `interrupt`, `set_permission_mode`.
- Continuing: `resume` (session ID), `continue`, `forkSession`.
- Cost in streaming mode: per-turn `usage`, but `total_cost_usd` and `modelUsage` are running totals for the call. Reset by `/clear`, `/reset`, or `/new`. Read the latest result, not a sum. (cost-tracking)
- Options relevant to an eval harness (TypeScript/Python names): `maxTurns`/`max_turns`, `maxBudgetUsd`/`max_budget_usd` (counts only the call's own spend), `plugins`, `tools`, `allowedTools`/`allowed_tools`, `disallowedTools`, `permissionMode`/`permission_mode`, `canUseTool`/`can_use_tool`, `env` (replaces the subprocess environment in TypeScript, merges in Python), `settingSources`/`setting_sources` (`[]` disables user, project, and local settings), `model`, `effort`, `agents`, `includePartialMessages`, `forwardSubagentText`.

### 4.3 AskUserQuestion and permission prompts from code

Source: https://code.claude.com/docs/en/agent-sdk/user-input.md; https://code.claude.com/docs/en/tools-reference.md ("AskUserQuestion tool behavior").

- Both permission prompts and AskUserQuestion reach the `canUseTool` callback (TypeScript `CanUseTool(toolName, input, options)` with `signal`, `suggestions`, `toolUseID`, `requestId`, and related fields; Python `can_use_tool(tool_name, input_data, context)`).
- `canUseTool` is not invoked for calls already allowed by `allowedTools`, allow rules, or the permission mode.
- For AskUserQuestion, `toolName === "AskUserQuestion"`. Input: `questions[]` with `question`, `header` (max 12 chars), `options[]` (2 to 4, each with `label` and `description`), `multiSelect`.
- Answer by returning allow with `updatedInput: {questions, answers}`, where `answers` maps question text to the chosen label (or an array or joined string for multi-select). Optional `response` for a free-form reply.
- Limits: not available in subagents spawned via the Agent tool; 1 to 4 questions per call; 2 to 4 options per question.
- Including AskUserQuestion: if you pass a `tools` array, include `AskUserQuestion` or Claude cannot ask.
- Interactive timeout: `askUserQuestionTimeout` (60s, 5m, 10m) auto-submits after no input in the terminal. The timer does not run in background sessions, screen-reader mode, or Remote Control.
- `PermissionRequest` hook can send notifications or allow calls. The `defer` decision lets a PreToolUse hook pause a call so the process can exit and resume later.

### 4.4 AskUserQuestion in headless mode

- Documented: `--permission-prompts none` "removes the tools that need an answer from a person, such as AskUserQuestion, so Claude can't call them." https://code.claude.com/docs/en/headless.md
- Documented: in `dontAsk` mode, "AskUserQuestion ... [is] denied even when an allow rule matches." Same page.
- Documented: in a Manual-mode `claude -p` run, "a call that needs approval is denied unless something approves it," for example a `PermissionRequest` hook or `--permission-prompt-tool`.
- `--permission-prompts <target>` (local help): `host` (the SDK host or `--permission-prompt-tool`) or `none`.
- Not documented: what plain `claude -p` does for AskUserQuestion when no host or hook answers it, with default permission handling. Verify before relying on it.
- Not documented for plugin eval: whether AskUserQuestion, when granted in `allowed_tools`, has any answer source. The docs list it among the read-only tools a case may request. I did not find what happens when no one answers.

### 4.5 Loading a plugin non-interactively

Sources: https://code.claude.com/docs/en/plugins/cli-reference.md, https://code.claude.com/docs/en/plugins/loading.md, https://code.claude.com/docs/en/plugins/marketplace-reference.md, https://code.claude.com/docs/en/agent-sdk/plugins.md, https://code.claude.com/docs/en/settings-reference.md.

- `--plugin-dir <path>`: a directory or `.zip`. Repeatable. Session-only. Directories load in place, not copied. Appears as `<name>@inline`. Shadows a same-named installed plugin for that session. Works with `-p`. Verified in local `claude --help`.
- `--plugin-url <url>`: fetches a `.zip` from a URL for the session; repeatable. Extracted to a temp directory first. Verified in local help. The docs describe no commit or ref pin for this flag.
- `CLAUDE_CODE_PLUGIN_DIRS`: mentioned in loading.md as a session-only plugin source. The variable is named there; its semantics are on the env-vars page, which I did not read.
- SDK: `plugins: [{type: "local", path}]`. Relative paths resolve from `cwd`. `~` is not expanded. A missing path is skipped silently, so check the init message's `plugins` and `plugin_errors` lists.
- Settings-based (persistent): `enabledPlugins` keyed as `"<name>@<marketplace>": true` (or `false`) in `settings.json` at user, project, local, flag, or managed scope; `extraKnownMarketplaces` maps a name to `{"source": {...}}`. Example from marketplace-reference.md:
  ```json
  {"extraKnownMarketplaces": {"your-marketplace": {"source": {"source": "git", "url": "https://git.example.com/your-org/your-marketplace.git", "ref": "main"}}}}
  ```
  The `--settings <file-or-json>` flag adds a settings layer for one session.
- Pinned commit: the marketplace plugin source supports `ref` (branch or tag) and `sha` (full 40-character commit SHA) for `github`, `url`, and `git-subdir` sources. With both, Claude Code checks out the `sha`. The `git` marketplace source takes `#ref` on the command line. The archive plugin source takes `sha256`. This is the documented way to pin a version.
- Non-interactive install: `claude plugin install <name>@<marketplace> -y` (the `-y` flag is in local help). Without `-y` or `--accept-command`, a non-TTY install is refused when a marketplace command must be confirmed.
- Scope: `claude plugin install -s user|project|local`.
- Note: `--bare` does not load installed plugins. `--plugin-dir` still loads, but hooks from a plugin loaded by flag do not run in bare mode (headless.md).

### 4.6 OpenTelemetry export

Sources: https://code.claude.com/docs/en/monitoring-usage.md (partially read; the first 100k characters of 172k), https://code.claude.com/docs/en/plugins/measure.md.

- Enable: `CLAUDE_CODE_ENABLE_TELEMETRY=1`, `OTEL_METRICS_EXPORTER` (otlp, prometheus, console, none), `OTEL_LOGS_EXPORTER` (otlp, console, none), `OTEL_EXPORTER_OTLP_PROTOCOL` (no default), `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS`. Temporality: `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE` defaults to `delta`.
- Metrics (name, unit, attributes):
  - `claude_code.cost.usage` (USD): `model`, `query_source` (`main`, `subagent`, `auxiliary`), `speed`, `effort`, `agent.name`, `skill.name`, `plugin.name`, `marketplace.name`, `mcp_server.name`, `mcp_tool.name`.
  - `claude_code.token.usage` (tokens): `type` (`input`, `output`, `cacheRead`, `cacheCreation`), plus the same attributes as cost. `input` excludes cache tokens.
  - `claude_code.session.count`, `claude_code.active_time.total` (s), `claude_code.lines_of_code.count`, `claude_code.commit.count`, `claude_code.pull_request.count`, `claude_code.code_edit_tool.decision`.
- Events:
  - `claude_code.api_request`: `model`, `cost_usd` (estimated), `cost_usd_micros`, `duration_ms`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_creation_tokens`, `cache_creation_5m_tokens`, `cache_creation_1h_tokens`, `request_id`, `query_source`, plus attribution attributes.
  - `claude_code.api_error`, `claude_code.api_refusal`.
  - `claude_code.tool_result`: `tool_name`, `success`, `duration_ms`, `tool_result_size_bytes`, and others.
  - `claude_code.tool_decision`: `decision`, `source`, `permission_mode`.
  - `claude_code.user_prompt`, `claude_code.assistant_response` (content redacted unless `OTEL_LOG_USER_PROMPTS` / `OTEL_LOG_ASSISTANT_RESPONSES` are set).
  - Every event carries `prompt.id` linking events from one user prompt. (Session ID attribute not confirmed on the part I read.)
- Plugin and skill names: redacted to `custom` or `third-party` unless `OTEL_LOG_TOOL_DETAILS=1`. Per measure.md, `plugin_installed`, `skill_activated`, and `plugin_loaded` events exist. My read of monitoring-usage.md did not reach their attribute lists; the measure page is the source for their existence.
- Subagents: `agent_id` and `parent_agent_id` on events (Claude Code v2.1.310+).
- Caveats (documented): `cost_usd` is "an estimated cost in USD"; `claude_code.cost.usage` is "Cost of the Claude Code session" and is not described as exact.
- Eval interaction: not documented. The eval run's environment allowlist does not list `OTEL_*`, so exporting from inside eval runs is not documented as working.
- Telemetry is for administrators; measure.md notes that Claude Code does not report plugin usage back to plugin authors.

### 4.7 Plugin measurement and usage

- `claude plugin details <name>`: component inventory and projected token cost, including the always-on share (names and descriptions) and on-invoke share. Projected values are estimates. https://code.claude.com/docs/en/plugins/measure.md
- `/usage` (in session, subscription sign-in only): per-category breakdown of usage across skills, subagents, plugins, MCP servers. https://code.claude.com/docs/en/costs.md; What's New week 21: https://code.claude.com/docs/en/whats-new/2026-w21.md
- `/doctor`: lists user-installed skills, MCP servers, and plugins not used recently. https://code.claude.com/docs/en/plugins/measure.md

---

## 5. Assessment of fit

What the tooling covers well as it stands:
- A clean two-arm pass-rate comparison: plugin vs no plugin, with repeated runs, concurrency up to 8, deterministic graders, LLM graders with 2-of-3 voting, a CI exit code, and a JSON document. Good for regression gating of one plugin version.
- Checking whether a skill fires on realistic prompts (`tool_used: Skill`, reported as indicator in two-arm runs).

What it does not cover for this team:
- Version A vs version B as a first-class comparison. Plugin eval has no such arm. skill-creator's blind A/B exists but is for skills, is a plugin rather than core CLI, and runs in subagents.
- Per-run token counts, per-run cost, per-run duration, and sub-agent accounting in plugin eval output. The team's token and time comparisons would need the SDK or headless JSON, or OTEL.
- Multi-turn scenarios with a simulated user. Plugin eval runs one prompt per run. Multi-turn with a simulated user would have to be built on the Agent SDK's streaming input mode, with `canUseTool` answering AskUserQuestion.
- Harnesses other than Claude Code. Plugin eval cannot run Codex CLI, Kimi Code, OpenCode, or Pi. Nothing in the Anthropic pages reviewed covers those harnesses.
- Environment fidelity: plugin eval is deliberately isolated from the user's settings, CLAUDE.md, other plugins, and shell env. That is good for plugin-vs-none, but it is not how a user's machine looks.
- Judge noise. The docs say so. Use deterministic graders where possible; pin `--judge-model`.

Can it be used for the Claude Code part of a multi-harness evaluation?
- Yes for pass rates, Δ against no plugin, skill triggering, and CI gating on the Claude Code side.
- Not as the sole metric source for tokens, dollars, and time, since per-run figures are not in its output. For those, a thin harness is needed.
- A reasonable split (my recommendation, not an Anthropic recommendation): use plugin eval for the quality and triggering arms; use headless `claude -p --output-format stream-json` or the Agent SDK for per-run tokens, cost, duration, and multi-turn runs, with `--plugin-dir` per version and `--setting-sources`/`settingSources: []` to limit ambient config. Normalize those into your own schema across all four other harnesses. Verify the raw CLI JSON field names with one run first.
- Do not use `--bare` if the plugin's hooks are part of what is being measured.

---

## 6. Unconfirmed or open items

1. Launch date and introducing version of `claude plugin eval` (docs say 2.1.269 minimum; the changelog entry I could read is 2.1.319).
2. Raw CLI `--output-format json` key names beyond what the SDK types show. Verify with one run.
3. Per-run tokens, per-run cost, per-run duration, and sub-agent accounting in plugin eval output. Not documented.
4. Whether plugin eval saves transcripts to disk. Not documented.
5. Default model when `ANTHROPIC_MODEL` is set (docs and offline reference conflict) and the default judge model (docs: background-task model; CLI help: haiku).
6. What plain `claude -p` does with AskUserQuestion when no one answers.
7. Whether `OTEL_*` variables reach eval child runs. Not documented.
8. Whether the skill-creator's subagent runs load the plugin's hooks or other skills. Not documented.
9. The time window and unit for `/skill-doctor` counts and costs. Not on the page read.
10. `CLAUDE_CODE_PLUGIN_DIRS` semantics (named on loading.md; env-vars page not read).
11. Whether `--plugin-url` accepts a commit pin. Docs describe only a zip URL.
12. `monitoring-usage.md` attribute lists for `plugin_loaded` and `skill_activated` (partially read).
13. skill-creator `references/schemas.md` and the agents files (not read).
14. agentskills.io evaluation guide (https://agentskills.io/skill-creation/evaluating-skills), referenced by skills.md; not read.

---

## Sources

- https://code.claude.com/docs/llms.txt (docs index)
- https://code.claude.com/docs/en/claude_code_docs_map.md (docs map; truncated)
- https://code.claude.com/docs/en/plugin-evals.md (eval, primary source)
- https://code.claude.com/docs/en/plugins/measure.md (cost, usage, /skill-doctor, OTEL events)
- https://code.claude.com/docs/en/skills.md (skill-creator eval workflow; /skill-doctor)
- https://code.claude.com/docs/en/headless.md (claude -p, output formats, permissions, bare mode)
- https://code.claude.com/docs/en/agent-sdk/cost-tracking.md (usage and cost fields)
- https://code.claude.com/docs/en/agent-sdk/user-input.md (canUseTool, AskUserQuestion)
- https://code.claude.com/docs/en/agent-sdk/typescript.md (options, SDKResultMessage, query methods)
- https://code.claude.com/docs/en/agent-sdk/python.md (ClaudeAgentOptions, ResultMessage, ClaudeSDKClient)
- https://code.claude.com/docs/en/agent-sdk/plugins.md (SDK plugin loading)
- https://code.claude.com/docs/en/monitoring-usage.md (OpenTelemetry; partially read)
- https://code.claude.com/docs/en/plugins/loading.md (plugin loading, enabledPlugins, versions)
- https://code.claude.com/docs/en/plugins/cli-reference.md (plugin commands, --plugin-dir, --plugin-url, eval flags)
- https://code.claude.com/docs/en/plugins/marketplace-reference.md (ref, sha, source types)
- https://code.claude.com/docs/en/tools-reference.md (AskUserQuestion behavior)
- https://code.claude.com/docs/en/changelog.md (partially read)
- https://code.claude.com/docs/en/whats-new/2026-w16.md, https://code.claude.com/docs/en/whats-new/2026-w21.md
- https://raw.githubusercontent.com/anthropics/claude-plugins-official/main/plugins/skill-creator/skills/skill-creator/SKILL.md (skill-creator implementation)
- Local: `claude --version`, `claude --help`, `claude -p --help`, `claude plugin --help`, `claude plugin eval --help`, `claude plugin eval init --help`, `claude plugin validate --help`, `claude plugin install --help`
