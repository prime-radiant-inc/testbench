// Hidden checks that run a scenario's data-driven cases against the agent's solution.
//
// Beside this file are case_harness.mjs, cases.ts (which exports `cases`, each with a group,
// a name, a run function and an expected value) and target.json, which names the solution
// file within the workspace: {"solution": "<path within the workspace>"}. The harness runs in
// a child process with a time limit, so a solution that hangs cannot hang the checks. It
// writes the number of cases first, then one JSON line per case, in order, to a results file
// in a temporary folder; this script reads that file once the child has ended. Whatever the
// solution prints is passed through for a person to read and is never interpreted. A case with
// no result is not passed. The last line of standard output is {"passed": n, "total": m},
// where m is the count the harness wrote first.
//
// Known limit: the solution is loaded in the same process that compares its answers, so these
// checks do not defend against a solution written to cheat. They grade honest attempts.
import { spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const CHECKS = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = '/work';
const TIMEOUT_MS = 60_000;

const { solution } = JSON.parse(readFileSync(join(CHECKS, 'target.json'), 'utf8'));
const casesPath = join(CHECKS, 'cases.ts');
const { cases } = await import(pathToFileURL(casesPath));
const scratch = mkdtempSync(join(tmpdir(), 'cases-'));
const resultsPath = join(scratch, 'results.jsonl');
// The harness loads a copy, so a package.json in the workspace cannot change how Node loads
// the solution. A missing file is passed on as it is, so the reason given still names it.
const original = join(WORKSPACE, solution);
const solutionPath = existsSync(original) ? join(scratch, basename(original)) : original;
if (solutionPath !== original) copyFileSync(original, solutionPath);

const child = spawnSync(
  process.execPath,
  [join(CHECKS, 'case_harness.mjs'), casesPath, solutionPath, resultsPath],
  {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
    timeout: TIMEOUT_MS,
    // SIGKILL, because a solution could catch the default SIGTERM and keep running.
    killSignal: 'SIGKILL',
    maxBuffer: 64 * 1024 * 1024,
  },
);

// The child's output, ended with a newline so nothing it left unfinished joins a line below.
function passThrough(stream, text) {
  if (text) stream.write(text.endsWith('\n') ? text : text + '\n');
}
passThrough(process.stdout, child.stdout);
passThrough(process.stderr, child.stderr);

function parse(line) {
  try {
    const value = JSON.parse(line);
    return value !== null && typeof value === 'object' ? value : null;
  } catch {
    return null;
  }
}

const results = existsSync(resultsPath) ? readFileSync(resultsPath, 'utf8') : '';
// A kill at the time limit can cut the last line short; it then parses as nothing.
const events = results.split('\n').filter(line => line.trim() !== '').map(parse);
const total = events[0]?.total;
if (!Number.isInteger(total)) {
  console.log('the case harness never announced how many cases it would run');
  process.exit(1);
}

let reported = 0;
let passed = 0;
for (const event of events.slice(1)) {
  if (typeof event?.importError === 'string') {
    console.log(`the solution could not be loaded: ${event.importError}`);
  } else if (typeof event?.pass === 'boolean') {
    console.log(JSON.stringify(event));
    if (event.pass) passed += 1;
    reported += 1;
  }
}

if (child.error?.code === 'ETIMEDOUT') {
  console.log(`the case harness was stopped at the ${TIMEOUT_MS / 1000}-second limit`);
} else if (child.error) {
  console.log(`the case harness was stopped: ${child.error.message}`);
} else if (child.status !== 0) {
  console.log(`the case harness exited with code ${child.status ?? child.signal}`);
}
for (const missing of cases.slice(reported)) {
  console.log(`no result: ${missing.group} / ${missing.name}`);
}
console.log(JSON.stringify({ passed, total }));
