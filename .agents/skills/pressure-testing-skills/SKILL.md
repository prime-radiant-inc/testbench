---
name: pressure-testing-skills
description: Use when comparing how alternative skill wording changes real coding-agent behavior under pressure, including whether the agent saw the guidance in time.
---

# Pressure testing skills

Work from the Testbench root. See [the local drivers](../../../skill-tests/README.md).

1. Name one observable failure from an actual report. Write down what would count as a failure, an invalid session, a useful solution and a regression. Keep examples synthetic.
2. Pin a release, model, client and permission policy. Prepare the full plugin, a copy with just the disputed passage removed and a copy with one change. Inspect the diffs. Use opaque paths and rotate launch order within groups.
3. Give fresh agents identical small, working repositories. Include the real constraint and a reason to take the shortcut. Keep the hypothesis and scoring instructions out of the workspace. For a wording comparison, require the full reference before editing. For a separate discovery check, leave the skill choice to the agent.
4. Try one group first. Check the prompt digest and the actual skill and reference content delivered before the first relevant action. A skill invocation alone can miss a linked document. Record missing exposure or an interrupted run separately. Stop to repair a broken setup.
5. For a small screen, collect five fresh attempts per variant. Keep the raw tool inputs, outcomes and final tree, including untracked files, in the ignored run folder. Check the first attempt even if the final state looks fine. Exercise the output against the original failure and a separate case. Read flagged matches in context.
6. Report counts with denominators and link to actual turns. Separate observed actions from agent claims. A clean sweep can mean the scenario was too easy. Before recommending a skill change, reproduce the effect on a new scenario and check that the original purpose of the guidance still holds.
