// Ported from smevals examples/code-authoring/checkers/ts-case-harness.mjs
// (branch wip/studio, commit 94a8c20). It differs from the source only in
// where `emit` writes: each line is appended to the results file named by
// the third argument, not printed to standard output. The solution shares
// this process's standard output, so anything it prints could otherwise
// garble or imitate a result line. Appending synchronously keeps every line
// written before a kill at the time limit.
//
// Child process of the run-tests checker. Imports a cases module and a
// solution module (node strips TS types natively), runs every case, and
// emits one NDJSON line per case so the parent can salvage partial
// results if it has to kill us on timeout.
import { appendFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [casesPath, solutionPath, resultsPath] = process.argv.slice(2);
const emit = (obj) => appendFileSync(resultsPath, JSON.stringify(obj) + "\n");

function sortKeys(v) {
  if (Array.isArray(v)) return v.map(sortKeys);
  if (v && typeof v === "object")
    return Object.fromEntries(
      Object.keys(v)
        .sort()
        .map((k) => [k, sortKeys(v[k])])
    );
  if (typeof v === "number" && !isFinite(v)) {
    if (Number.isNaN(v)) return "__NaN__";
    if (v === Infinity) return "__Infinity__";
    if (v === -Infinity) return "__-Infinity__";
  }
  return v;
}
const canon = (v) => JSON.stringify(sortKeys(v));

const { cases } = await import(pathToFileURL(casesPath));

// Emit total count first so the parent knows how many cases were meant to
// run even if the solution import hangs or fails.
emit({ total: cases.length });

let solution;
try {
  solution = await import(pathToFileURL(solutionPath));
} catch (err) {
  emit({ importError: String(err) });
  process.exit(0);
}

for (const c of cases) {
  try {
    const got = c.run(solution);
    if (canon(got) === canon(c.expect)) {
      emit({ group: c.group, name: c.name, pass: true });
    } else {
      emit({ group: c.group, name: c.name, pass: false, expected: c.expect, got });
    }
  } catch (err) {
    emit({ group: c.group, name: c.name, pass: false, error: String(err) });
  }
}
