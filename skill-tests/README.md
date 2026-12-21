# Local skill pressure tests

Use the [pressure testing skill](../.agents/skills/pressure-testing-skills/SKILL.md) for small wording comparisons. The [statement importer](2799/README.md) is a worked example. For containerized, metered comparisons see [Testbench](../README.md).

## Tools

These are executable snapshots from Toolsmith commit `244fc581dba7d04a31ae7329035408a32c48f23e`, copied from its `bin/` directory without edits. Use the copies here to reproduce a run. Update them together with the recorded source commit. The installed copies and global skills are independent.

- [rex-claude-session](tools/rex-claude-session) runs interactive Claude Code through the Rex CLI. Use a separate signed-in Claude config and a different fixture directory per session. Start and send accept `--dry-run`. Check the prompt digest in the summary and use render for complete tool inputs.
- [agy-session-summary](tools/agy-session-summary) reads a saved Antigravity CLI stream. Check the actual file reads, since user-installed skills may also be available.
- [codex-clean-session](tools/codex-clean-session) runs scripted Codex CLI sessions using a separate home.
- [ab-eval-tally](tools/ab-eval-tally) aggregates the older paired conversation reviews. Its schema is specific to that workflow.

Run a tool with `--help` for the input format and side effects. These local sessions have the host's permissions and consume the selected account's quota. Use only trusted fixtures and synthetic data. Never send credentials through Rex arguments. Keep logs and per-user configuration outside Git. Only stop sessions created for the current run.

The underlying Rex guide is available via `rex __internal skill`. The upstream [wording test guidance](https://github.com/obra/superpowers/blob/v7.1.0/skills/writing-skills/SKILL.md#L295-L305) and [pressure scenarios](https://github.com/obra/superpowers/blob/v7.1.0/skills/writing-skills/references/testing-skills-with-subagents.md) explain how to design a comparison.
