# Reporting a security issue

[Report a vulnerability privately on GitHub](https://github.com/prime-radiant-inc/testbench/security/advisories/new).
Keep the details out of public issues and pull requests. Include the Testbench commit,
the affected component, what became accessible and the smallest example you can reproduce
with synthetic data. Replace credentials with placeholders even in a private report.

Examples include an agent reading the meter's API key, accessing hidden checks, or
writing to host files outside the workspace and other intended mounts.

## Sharing evidence

Keep keys files, local configuration and raw run folders private. A generated HTML page
can contain the full conversation, tool arguments and local paths. Check any excerpt
before sharing it. If a key was exposed, revoke it with the provider.

## Running contributions

Review changes to scenarios, checks, Dockerfiles and scripts before running them with
credentials or on a shared host. Public CI runs lint, type checks and the non-Docker
tests. Keep live model calls and remote runs out of pull request workflows.
