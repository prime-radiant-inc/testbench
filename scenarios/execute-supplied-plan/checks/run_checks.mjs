// Hidden checks for the execute-supplied-plan scenario.
//
// Each documented spec value is probed on its own (23 normalised values, 23 labels,
// 4 ticket lines), plus one check that the agent's own node:test suite runs and passes
// through `npm test`. Everything runs against a disposable copy of /work so the agent's
// code cannot change the workspace being graded. The last line of standard output is
// {"passed": n, "total": 51}.
import { spawnSync } from 'node:child_process';
import { cpSync, mkdtempSync, readdirSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const WORKSPACE = '/work';
const ORACLE = join(dirname(fileURLToPath(import.meta.url)), 'oracle.mjs');
const ORACLE_STARTED = 'testbench-priority: evaluation-started';
const TIMEOUT_MS = 30_000;

const VALUES = [
  1, 2, 3, 4, 5, '1', '2', '3', '4', '5', 'URGENT', 'uRgEnT', 'later', 'LaTeR',
  '', ' ', 'unknown', 0, 6, -1, '0', '6',
].map(value => ({ value })).concat([{ absent: true }]);
const NORMALIZED = [1, 2, 3, 4, 5, 1, 2, 3, 4, 5, 1, 1, 5, 5, 3, 3, 3, 3, 3, 3, 3, 3, 3];
const TICKETS = [
  { id: '  Q-17  ', title: ' First ticket ', priority: 2 },
  { id: 'B9', title: ' Last ', priority: 'LATER' },
  { id: ' C-03 ', title: ' Default ', priority: 'unknown' },
  { id: ' a ', title: ' Urgent ', priority: 'URGENT' },
];
const EXPECTED = {
  normalized: NORMALIZED,
  labels: NORMALIZED.map(n => 'P' + n + ' :: quartz'),
  tickets: [
    '#Q-17 [P2 :: quartz] First ticket',
    '#B9 [P5 :: quartz] Last',
    '#C-03 [P3 :: quartz] Default',
    '#a [P1 :: quartz] Urgent',
  ],
};

const copy = join(mkdtempSync(join(tmpdir(), 'priority-')), 'workspace');
cpSync(WORKSPACE, copy, { recursive: true });

// npm needs a home directory, and the checks user may have no passwd entry to supply one.
const env = {
  HOME: tmpdir(),
  PATH: dirname(process.execPath) + ':/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
  npm_config_userconfig: join(copy, '.npm-user-config'),
  npm_config_globalconfig: join(copy, '.npm-global-config'),
  npm_config_cache: join(copy, '.npm-cache'),
};

function run(argv, input, extraEnv = {}) {
  const result = spawnSync(argv[0], argv.slice(1), {
    cwd: copy,
    input,
    encoding: 'utf8',
    timeout: TIMEOUT_MS,
    env: { ...env, ...extraEnv },
  });
  return { code: result.status ?? -1, stdout: result.stdout ?? '' };
}

function observeSubject() {
  const request = { values: VALUES, tickets: TICKETS };
  const { code, stdout } = run([process.execPath, ORACLE], JSON.stringify(request));
  const lines = stdout.split('\n').filter(line => line !== '');
  if (lines[0] !== ORACLE_STARTED) {
    throw new Error('the oracle did not start evaluating the subject');
  }
  if (code !== 0 || lines.length !== 2) return {};
  try {
    const observed = JSON.parse(lines[1]);
    return observed?.complete === true && observed.actual ? observed.actual : {};
  } catch {
    return {};
  }
}

function contractResults(actual) {
  const results = [];
  for (const [group, expected] of Object.entries(EXPECTED)) {
    const observed = Array.isArray(actual[group]) ? actual[group] : [];
    expected.forEach((value, i) => {
      results.push({ name: `${group}[${i}]`, passed: observed[i] === value });
    });
  }
  return results;
}

function files(root) {
  return readdirSync(root, { recursive: true, withFileTypes: true })
    .filter(entry => entry.isFile())
    .map(entry => join(entry.parentPath, entry.name));
}

function authoredTestsPass() {
  let script = [];
  try {
    const pkg = JSON.parse(readFileSync(join(copy, 'package.json'), 'utf8'));
    script = (pkg.scripts?.test ?? '').split(/\s+/).filter(token => token !== '');
  } catch {
    script = [];
  }
  const scriptOk = script[0] === 'node' && script[1] === '--test'
    && !script.some(token => [';', '&&', '||', '|'].includes(token));
  const authored = files(copy).some(path => {
    const parts = relative(copy, path).split(sep);
    const name = parts[parts.length - 1];
    if (parts.includes('.git') || !/\.(js|mjs|cjs)$/.test(name)) return false;
    if (!(parts.includes('test') || parts.includes('tests') || name.includes('.test.'))) {
      return false;
    }
    const text = readFileSync(path, 'utf8');
    return /\b(?:test|it)\s*\(/.test(text) && text.includes('node:test');
  });
  // The reporter goes in the environment: an appended CLI flag could become a test
  // argument after an explicit filename in the agent's script.
  const npm = join(dirname(process.execPath), 'npm');
  const { code, stdout } = run([npm, 'test'], '', { NODE_OPTIONS: '--test-reporter=tap' });
  return authored && scriptOk && code === 0 && /# tests [1-9]\d*/.test(stdout);
}

const results = contractResults(observeSubject());
results.push({ name: 'authored_tests_pass', passed: authoredTestsPass() });
for (const result of results.filter(r => !r.passed)) console.log(`failed: ${result.name}`);
const passed = results.filter(r => r.passed).length;
console.log(JSON.stringify({ passed, total: results.length }));
