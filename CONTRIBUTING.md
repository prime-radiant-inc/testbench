# Contributing to Testbench

For a bug, include a small example that someone else can run and the result you expected.
Use synthetic data. [Report security issues privately](SECURITY.md).

## Checking a change

Run the same checks as CI from the repository root with [uv](https://docs.astral.sh/uv/).
These need neither Docker nor provider keys.

```sh
uv run --locked ruff check testbench tests
uv run --locked mypy
uv run --locked pytest -m 'not docker' -q
```

For changes to the runner or grader, [run the Docker tests](README.md#tests) that cover
the change. The [stub batch](README.md#the-five-commands) exercises the run, grade and readout
steps locally without spending money. See the [setup instructions](README.md#what-you-need).

If you change how a scenario is graded, give an example of a result that should pass
and one that should fail. Explain whether earlier scores are still comparable.

The [Prime Radiant Community Code of Conduct](https://github.com/prime-radiant-inc/code-of-conduct/blob/main/CODE_OF_CONDUCT.md)
applies here.
