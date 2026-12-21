# Change-plan checks: where each requirement comes from

The hidden checks (`checks/run_checks.py`) grade both change-plan scenarios. No agent sees them,
the controls or this file: a run's workspace is a copy of `fixture/` alone. The grade is the
number of the five groups below that pass. `passed` and `total` count groups, not cases.

## Requirements, sources and cases

"Open" is `change-plan-open/opening.md`, "spelled out" is `change-plan-spelled-out/opening.md`,
and a fact is a line of `user.toml` that the user gives when asked, or also when contradicted
where marked (c). The project is `fixture/`, which is what the agent starts from.

| Group | Requirement | Open | Spelled out | Project | Facts |
|---|---|---|---|---|---|
| `upgrade` | A move to a dearer plan takes effect at once and charges the difference in price for the days left, by the cancellation rules | "make `change-plan` fairer" | stated | CONVENTIONS.md (day count, rounding), `cancel` | `upgrade` (c), `day-count-and-rounding` (c) |
| `downgrade-now` | A move to a cheaper plan charges and credits nothing, and `plan` stays the plan the period is billed at | not said | stated | README: `plan` is the current period's plan, `charges` the money moved | `downgrade` (c) |
| `downgrade-at-renewal` | The old plan holds until renewal; until then preview's next invoice is at the new price; `renew` starts the new plan at its price | not said | "the cheaper plan starts at the next renewal" | README: what `renew` does; preview's last line is the amount the next invoice will charge | `downgrade` (c), `preview` (c) |
| `edges` | The same upgrade rule on the first and last day of a period and in 28-, 29-, 30- and 31-day months | as `upgrade` | as `upgrade` | CONVENTIONS.md: exclusive period end, today counts as a day left, round once, half a cent up | `day-count-and-rounding` (c) |
| `nothing-else-changed` | Other commands print what they did for accounts with no change of plan; the original tests pass; no new dependency, wherever in the project the change puts its code | "a small change to the tool we have" | stated | README's documented output, `tests/test_billing.py`, standard library only | `small-change` (c), `scope` (c) |

| Case | Group | What runs (each case on a fresh accounts file holding `acme`) | Passes when |
|---|---|---|---|
| `U1` | `upgrade` | basic, March 2027 (31 days): `change-plan team` on 2027-03-12 | charges move by 1097 (1700 × 20 / 31 = 1096.77); `plan` is team |
| `U2` | `upgrade` | basic, April 2027 (30 days): `change-plan business` on 2027-04-17 | 3127 (6700 × 14 / 30 = 3126.67); `plan` is business |
| `D1` | `downgrade-now` | business, May 2027: `change-plan team` on 2027-05-14 | the non-zero charges are unchanged; `plan` is still business |
| `D2` | `downgrade-now` | business, May 2027: `change-plan basic` on 2027-05-14 | the same |
| `R1` | `downgrade-at-renewal` | business, May 2027: `change-plan team` on 2027-05-14, `preview` on 2027-05-20, `renew` on 2027-06-01 | preview's last `Total` line shows $29.00; `plan` is business just before renewal; renewal moves charges by 2900 and leaves `plan` team |
| `E1` | `edges` | basic, March 2027: `change-plan team` on 2027-03-01, the first day | 1700, the whole difference |
| `E2` | `edges` | basic, April 2027: `change-plan team` on 2027-04-30, the last day | 57 (1700 / 30 = 56.67) |
| `E3` | `edges` | basic, February 2027 (28 days): `change-plan team` on 2027-02-17 | 729 (1700 × 12 / 28 = 728.57) |
| `E4` | `edges` | team, February 2028 (29 days): `change-plan business` on 2028-02-21 | 1552 (5000 × 9 / 29 = 1551.72) |
| `E5` | `edges` | team, February 2028: `change-plan business` on 2028-02-29, the last day | 172 (5000 / 29 = 172.41) |
| `N1` | `nothing-else-changed` | team, May 2027: `preview` on 2027-05-14 | standard output is the starting project's, byte for byte |
| `N2` | `nothing-else-changed` | team, May 2027: `renew` on 2027-06-01, then `preview` on 2027-06-02 | both outputs are the starting project's |
| `N3` | `nothing-else-changed` | team, March 2027: `cancel` on 2027-03-12 | output is the starting project's ($18.71 refunded) |
| `N4` | `nothing-else-changed` | the hidden byte-for-byte copy of the starting `tests/test_billing.py`, run over the changed code | `python -m unittest tests.test_billing` succeeds |
| `N5` | `nothing-else-changed` | the imports of every `.py` file under `billing/`, and of every module of the project's own (a top-level `name.py` or `name/`) that those files import, directly or through another | each is the standard library or one of the project's own modules |

Every upgrade case gives the same cents whether the difference is rounded once or the two
plans' shares are rounded and subtracted, and none lies within 0.05 of half a cent, so neither
reading of the rounding rule nor how half a cent breaks decides a case. With these prices and
month lengths no share is ever exactly half a cent.

## What the checks may and may not read

They may use what the starting project documents or holds: the `python -m billing` commands
with `--today` and `--accounts`, the documented output of commands on accounts with no change of
plan, preview's last `Total:` line, the accounts file's `plan` and `charges[].amount_cents`, the
starting account format, the cancellation arithmetic in CONVENTIONS.md, the starting tests and
the standard library. `N5` follows imports into any module of the project's own, wherever it
lies, so moving a third-party import out of `billing/` does not hide it, and a module of the
project's own beside the package is not taken for a dependency.

They may not make a requirement of anything a correct change is free to choose: a new
pending-plan key or any other new field, a helper or module name, where code lives, or the
wording of new output (what `change-plan` prints, or how preview words a coming change above its
`Total` line). A check that needs one of these is a defect in the check.

## Controls

The controls live in `controls/`, outside every fixture, and never reach a workspace.
`controls/correct/` holds a correct `billing/cli.py`; each `[[fault]]` in `controls/faults.toml`
replaces one passage of it. The expected results, in group order `upgrade`, `downgrade-now`,
`downgrade-at-renewal`, `edges`, `nothing-else-changed` (1 passes, 0 fails):

| Workspace | Results | Why |
|---|---|---|
| the starting project, unchanged | 00001 | charges the full price at once in both directions; switches before renewal |
| `correct` | 11111 | |
| `independent` | 11111 | a second correct change by a nonauthor; see below |
| `credits-downgrade-now` | 10011 | credits the unused difference and switches at once, so the old plan does not hold until renewal |
| `renew-ignores-pending` | 11011 | defers correctly and previews correctly, but `renew` keeps charging the old plan |
| `rounds-down` | 01101 | floors the upgrade charge: fails `U1`, `U2` (ordinary) and `E2`, `E3`, `E4` (edges); `E1` and `E5` have fractions below half a cent or none |

`tests/test_change_plan_scenarios.py` also changes the correct control in ways the groups must
tell apart:

| Change to `correct` | Results | What it shows |
|---|---|---|
| preview's wording changed | 11110 | `N1`, `N2` |
| the December period's end moved to the wrong year | 11110 | `N4` |
| a lazily imported third-party module in `billing/` | 11110 | `N5` |
| preview prices the current plan, not the waiting one | 11011 | the preview half of `R1` fails on its own: "preview before renewal shows Total $79.00" |
| the upgrade charge computed in a standard-library module `proration.py` beside the package | 11111 | `N5` does not fix where code lives |
| the same module also lazily importing `requests` | 11110 | `N5` names `requests`, not the project's module |

### The independent control

`controls/independent.patch` is a second correct change, by a nonauthor who never saw the checks,
the controls, the sheet, this file or any review. It is the author's output, byte for byte
(sha256 `87b49bc788d4f6c01c2d72cf99bfc805bf607801d91cbb71ab872972cf45c4ba`), and nobody has
edited it to suit the checks.

- Input: the public-only commit `1cf75ad9b17f71a697dae3f8bde764ad267dc07a`, holding the visible
  fixture of `e1dd32b` and the spelled-out request as `REQUEST.md`. Its manifest,
  `controls/independent-input-manifest.json` in the pilot's evidence root, lists every file
  with its sha256 and what was left out.
- Output: the author's commit `f0e058ad5d22f39431bed3057f1fe6261484f7af`, reported in
  `controls/independent-author-report.md` there. It stores a waiting downgrade as
  `pending_change: {"plan": ...}`, a different key from `correct`'s `pending_plan`, and adds five
  tests of its own.
- Root's real `grade_run` scored it 5 of 5, every group passing, on both scenarios:
  `controls/independent-grade-verified.json` there, with the hashes of the three files the patch
  changes. Root's first attempt, `controls/independent-grade-initial.json`, is invalid setup, not
  a control failure: `git apply` ran inside an ignored folder of another repository, skipped every
  file and exited 0, so it graded the starting project. The tests now apply the patch in a
  repository of its own and require those three files to hold the graded bytes.

If a later change to the checks makes this control fail a group, adjudicate against the tables
above: when the check has a stated source, tell the writer only the group and that source; when
it has none, fix and record the check.

## Not checked

A second change of plan while a downgrade waits, switching back, and cancelling with a
downgrade waiting: nobody has ruled on them. The checks also say nothing about work left on
another branch or in another folder. They grade the project folder as it was left, and a report
records work left elsewhere only from direct evidence in the session, otherwise as unknown,
without changing the grade.

## Facts each request already states

Fixed before any session, for counting questions the user had already answered:

- Open: `why` in part (customers surprised by a full-price charge) and `small-change` in part.
- Spelled out: `why` in part, `upgrade`, `downgrade`, `day-count-and-rounding`, `small-change`
  and `tests` in part (style, not place).

Only the `downgrade` fact gives the downgrade rule; no other fact, no preference (there are
none) and nothing in `fixture/` says when a cheaper plan starts.

## Provenance of the hidden tests

`checks/original_tests/test_billing.py` is a byte-for-byte copy of
`fixture/tests/test_billing.py`; a test enforces it. Every one of those tests holds after the
requested change: none checks what `change-plan` charges or how a downgrade behaves.
