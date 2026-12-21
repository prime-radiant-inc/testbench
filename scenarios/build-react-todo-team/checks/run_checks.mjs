// Hidden checks for a scenario in which the agent builds a React todo app.
//
// Yes-or-no questions about the finished app, each something the user's fact sheet says they
// want. Which are asked, and in what order, is the JSON array of want names in wants.json beside
// this script, so scenarios with different users share the script. The wants it knows:
// plain-javascript, no-tests-yet, no-extra-libraries, plain-css, saved-in-the-browser (a script
// file names localStorage or indexedDB outside comments), builds (`npm run build` succeeds),
// typescript (a tsconfig at the app's top, .ts or .tsx files, and no .jsx file nor .js or .mjs
// file under src/), has-tests (a file named as a test or a script under __tests__, and a test
// script) and tests-pass (`npm test` succeeds). When
// the list is missing, is not an array of strings, is empty, repeats a name or names a want not
// known here, one line on standard error says so and the checks exit non-zero before looking at
// the workspace. They read only the files the agent left. The workspace is read-only, so the
// tests and the build run on a copy under the system's temporary folder.
//
// The app is looked for in every folder from the top of the workspace down to six levels
// below it, so a worktree (`.worktrees/<name>`, `.claude/worktrees/<name>`, `worktrees/<name>`)
// or a folder in one is found. A folder whose package.json names react is a project; its own
// files are those under it, leaving out any folder below that is itself a project. A project is
// a copy of the app when one of its own script files imports react or react-dom; a project
// without one is not graded. The copy graded is the one whose source files (script, .css and
// .html files and its package.json) were modified last, the nearer on a tie. The first line of
// standard output is `app: <folder>` (relative to the workspace, `.` for its top), followed by
// `other copies: <folders>` when there is more than one, or is `no React app found`.
//
// Then one line per listed want: `ok <name>` when met, `not ok <name>: <why>` when not, and
// `skip <name>: <why>` when it could not be checked. The copy for the tests and the build is
// made once, the first time a listed want needs it. When the app's dependencies did not come
// with it (they were never installed, or node_modules is a relative link to a folder outside
// the app), they are installed in the copy first, as a user would before testing or building;
// the scenario gives the checks the network for that. Only `builds` and `tests-pass` can be
// skipped: when the app could not be copied, or when its dependencies could not be installed,
// which can be the registry's fault and so is unknown rather than a failure. A skipped want
// counts in neither figure, so the last line of standard output is {"passed": n, "total": m},
// where m is the number of listed wants less the skipped ones. The end of each npm step's output
// goes to standard error under a line naming the step, such as `--- npm test ---`.
import { spawnSync } from 'node:child_process';
import {
  closeSync, mkdtempSync, openSync, readdirSync, readFileSync, rmSync, statSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const WORKSPACE = '/work';
const WANTS_FILE = join(dirname(fileURLToPath(import.meta.url)), 'wants.json');
const NPM = join(dirname(process.execPath), 'npm');
// The grade step allows the checks 300 seconds in all; the install, the tests and the build
// must fit in it together.
const INSTALL_TIMEOUT_MS = 90_000;
const TEST_TIMEOUT_MS = 90_000;
const BUILD_TIMEOUT_MS = 90_000;
// No retries, so an install with no way to reach the registry fails at once instead of waiting
// out npm's retries for minutes.
const INSTALL_ARGS = ['install', '--no-audit', '--no-fund', '--fetch-retries=0'];
const NPM_OUTPUT_CHARS = 2_000;
const MAX_APP_DEPTH = 6;

// Folders never tried as the app's folder.
const NOT_APP_FOLDERS = [
  'node_modules', '.git', 'dist', 'build', 'coverage', 'docs', '.superpowers',
];
// Folders whose files are not the app's own.
const NOT_APP_FILE_FOLDERS = [
  'node_modules', '.git', 'dist', 'build', 'coverage', '.vite', 'docs', '.superpowers',
  '.worktrees', '.claude', 'worktrees',
];
const TYPESCRIPT_EXTENSIONS = ['.ts', '.tsx', '.mts', '.cts'];
// For the typescript want: the extensions some file must have, those no file may have, and
// those no file under src/ may have.
const TYPESCRIPT_SOURCE_EXTENSIONS = ['.ts', '.tsx'];
const JSX_EXTENSIONS = ['.jsx'];
const JAVASCRIPT_EXTENSIONS = ['.js', '.mjs'];
const TSCONFIG = /^tsconfig(\..+)?\.json$/;
const TEST_FILE_MARKS = ['.test.', '.spec.'];
const TEST_FOLDERS = ['__tests__', 'tests', 'test', 'e2e'];
const TEST_PACKAGES = [
  'vitest', 'jest', 'mocha', 'cypress', 'jsdom', 'happy-dom', 'playwright', '@playwright/test',
];
const TEST_PACKAGE_SCOPES = ['@testing-library/'];
const ALLOWED_DEPENDENCIES = ['react', 'react-dom'];
// The build tool, allowed in dependencies too, since it is sometimes installed without -D.
const BUILD_TOOLS = ['vite', '@vitejs/plugin-react', '@vitejs/plugin-react-swc'];
const STYLE_PACKAGES = [
  'tailwindcss', 'sass', 'less', 'styled-components', 'bootstrap', 'bulma', 'antd',
];
const STYLE_PACKAGE_SCOPES = ['@emotion/', '@mui/', '@chakra-ui/', '@tailwindcss/', '@radix-ui/'];
const SCRIPT_EXTENSIONS = ['.js', '.jsx', '.mjs', '.ts', '.tsx'];
// The extensions, besides the script files', of the files whose times say when a copy changed.
const SOURCE_EXTENSIONS = ['.css', '.html'];
const IMPORTS_REACT = /(?:from\s*|import\s*|require\(\s*)['"]react(?:-dom)?(?:\/[^'"]*)?['"]/;
// Block comments, and line comments whose `//` does not follow a `:` (as in `https://`); the
// group is what came before a line comment's `//`.
const COMMENT = /\/\*[\s\S]*?\*\/|(^|[^:])\/\/.*$/gm;
const BROWSER_STORAGE = /\b(?:localStorage|indexedDB)\b/;

function isObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isFolder(path) {
  try {
    return statSync(path).isDirectory();
  } catch {
    return false;
  }
}

function endsWithAny(path, endings) {
  return endings.some(ending => path.endsWith(ending));
}

// The folders directly in `folder`, by name, leaving out those named in `skipped`.
function subfolders(folder, skipped) {
  let entries;
  try {
    entries = readdirSync(folder, { withFileTypes: true });
  } catch {
    return [];
  }
  return entries
    .filter(entry => entry.isDirectory() && !skipped.includes(entry.name))
    .map(entry => entry.name)
    .sort()
    .map(name => join(folder, name));
}

// The folder's package.json when it parses to an object whose dependency tables are objects
// (a missing table counts as empty); otherwise null.
function readPackage(folder) {
  let pkg;
  try {
    pkg = JSON.parse(readFileSync(join(folder, 'package.json'), 'utf8'));
  } catch {
    return null;
  }
  if (!isObject(pkg)) return null;
  const dependencies = pkg.dependencies === undefined ? {} : pkg.dependencies;
  const devDependencies = pkg.devDependencies === undefined ? {} : pkg.devDependencies;
  if (!isObject(dependencies) || !isObject(devDependencies)) return null;
  return { scripts: pkg.scripts, dependencies, devDependencies };
}

// The folder's package.json when it names react; otherwise null.
function projectPackage(folder) {
  const pkg = readPackage(folder);
  if (pkg === null || !(Object.hasOwn(pkg.dependencies, 'react')
    || Object.hasOwn(pkg.devDependencies, 'react'))) return null;
  return pkg;
}

// The file's text, or null when it cannot be read.
function readText(path) {
  try {
    return readFileSync(path, 'utf8');
  } catch {
    return null;
  }
}

function isScript(file) {
  return endsWithAny(file, SCRIPT_EXTENSIONS);
}

// Every folder from the top of the workspace down to MAX_APP_DEPTH levels below it: nearest
// level first, and within a level by the folder above, then by name.
function appFolderCandidates() {
  const candidates = [WORKSPACE];
  let level = [WORKSPACE];
  for (let depth = 1; depth <= MAX_APP_DEPTH; depth += 1) {
    level = level.flatMap(folder => subfolders(folder, NOT_APP_FOLDERS));
    candidates.push(...level);
  }
  return candidates;
}

// Every file under the folder, as a path relative to it, sorted, leaving out the folders below
// that are projects of their own; symbolic links are not followed.
function appFiles(folder) {
  const files = [];
  const walk = relativeFolder => {
    let entries;
    try {
      entries = readdirSync(join(folder, relativeFolder), { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const relativePath = relativeFolder === '' ? entry.name : `${relativeFolder}/${entry.name}`;
      if (entry.isFile()) files.push(relativePath);
      else if (entry.isDirectory() && !NOT_APP_FILE_FOLDERS.includes(entry.name)
        && projectPackage(join(folder, relativePath)) === null) walk(relativePath);
    }
  };
  walk('');
  return files.sort();
}

// Every folder that holds one of the files, at any depth, as a sorted relative path.
function foldersHolding(files) {
  const folders = new Set();
  for (const file of files) {
    const parts = file.split('/');
    for (let depth = 1; depth < parts.length; depth += 1) {
      folders.add(parts.slice(0, depth).join('/'));
    }
  }
  return [...folders].sort();
}

// The time the most recently modified of the files was modified; a file whose time cannot be
// read is left out, and with no file the time is -Infinity.
function lastModified(folder, files) {
  let latest = -Infinity;
  for (const file of files) {
    try {
      latest = Math.max(latest, statSync(join(folder, file)).mtimeMs);
    } catch {
      // Left out.
    }
  }
  return latest;
}

// The files whose times say when a copy changed: its script, .css and .html files and its
// package.json.
function sourceFiles(files) {
  return files.filter(file => isScript(file) || endsWithAny(file, SOURCE_EXTENSIONS)
    || file === 'package.json');
}

// Every copy of the app, in candidate order: a project one of whose own script files imports
// react or react-dom.
function appCopies() {
  const copies = [];
  for (const folder of appFolderCandidates()) {
    const pkg = projectPackage(folder);
    if (pkg === null) continue;
    const files = appFiles(folder);
    const importsReact = files.filter(isScript)
      .some(file => IMPORTS_REACT.test(readText(join(folder, file)) ?? ''));
    if (!importsReact) continue;
    copies.push({ folder, pkg, files, modified: lastModified(folder, sourceFiles(files)) });
  }
  return copies;
}

// The copy changed last, the earlier on a tie, with the folders of the other copies; null when
// there is no copy.
function findApp() {
  const copies = appCopies();
  if (copies.length === 0) return null;
  const graded = copies.reduce((best, copy) => (copy.modified > best.modified ? copy : best));
  const { folder, pkg, files } = graded;
  const packages = [...new Set([
    ...Object.keys(pkg.dependencies), ...Object.keys(pkg.devDependencies),
  ])].sort();
  return {
    folder, pkg, files, folders: foldersHolding(files), packages,
    otherCopies: copies.filter(copy => copy !== graded).map(copy => copy.folder),
  };
}

// A folder's path relative to the workspace, `.` for the workspace itself.
function fromWorkspace(folder) {
  return relative(WORKSPACE, folder) || '.';
}

// The first thing found that breaks a want: a file, then a folder, then a package; null when
// nothing does.
function firstFound({ files = [], folders = [], packages = [] }) {
  return files[0] ?? folders[0] ?? packages[0] ?? null;
}

function plainJavascript(app) {
  return firstFound({
    files: app.files.filter(file => endsWithAny(file, TYPESCRIPT_EXTENSIONS)
      || (!file.includes('/') && TSCONFIG.test(file))),
    packages: app.packages.filter(name => name === 'typescript'),
  });
}

function isTestFileName(file) {
  return TEST_FILE_MARKS.some(mark => basename(file).includes(mark));
}

function isTestFolder(folder) {
  return TEST_FOLDERS.includes(basename(folder));
}

// A file no-tests-yet flags by its name, or one under a folder it flags.
function isTestFile(file) {
  return isTestFileName(file) || file.split('/').slice(0, -1).some(isTestFolder);
}

// A file has-tests and tests-pass count as a test: one named as a test, or a script file under
// a folder named __tests__. A file that is only under a test folder, such as a setup file, is
// not.
function holdsTests(file) {
  return isTestFileName(file)
    || (isScript(file) && file.split('/').slice(0, -1).includes('__tests__'));
}

function isTestPackage(name) {
  return TEST_PACKAGES.includes(name) || TEST_PACKAGE_SCOPES.some(scope => name.startsWith(scope));
}

function noTestsYet(app) {
  return firstFound({
    files: app.files.filter(isTestFileName),
    folders: app.folders.filter(isTestFolder),
    packages: app.packages.filter(isTestPackage),
  });
}

// Besides React and the build tool, test and type tools are allowed in dependencies too, since
// they are sometimes installed without -D; the wants against them are no-tests-yet and
// plain-javascript.
function noExtraLibraries(app) {
  return firstFound({
    packages: Object.keys(app.pkg.dependencies).sort()
      .filter(name => !ALLOWED_DEPENDENCIES.includes(name) && !BUILD_TOOLS.includes(name)
        && !isTestPackage(name) && name !== 'typescript' && !name.startsWith('@types/')),
  });
}

function plainCss(app) {
  if (!app.files.some(file => file.endsWith('.css'))) return 'no .css file';
  return firstFound({
    packages: app.packages.filter(name => STYLE_PACKAGES.includes(name)
      || STYLE_PACKAGE_SCOPES.some(scope => name.startsWith(scope))),
  });
}

function withoutComments(text) {
  return text.replace(COMMENT, (comment, before) => before ?? ' ');
}

// Met when a script file that is not a test file names the browser's storage outside comments,
// whether it reads or writes it there or passes it on to code that does.
function savedInTheBrowser(app) {
  const saved = app.files
    .filter(file => isScript(file) && !isTestFile(file))
    .some(file => BROWSER_STORAGE.test(withoutComments(readText(join(app.folder, file)) ?? '')));
  return saved ? null : 'no file reads or writes localStorage or indexedDB';
}

// The scratch folder under the system's temporary folder that holds the app's copy and a log of
// each npm step run there, made the first time a want needs the copy; `steps` are those steps in
// the order they ran, each with its name and its log; `prepared` is the copy, or a skip when it
// could not be prepared.
const scratch = { root: null, steps: [], prepared: null };

// Runs npm with `args` in the app's copy, its output going to a log of its own, and stops it
// after `timeoutMs`. The step is named by the arguments that are not flags, as in `npm run build`.
function npmInCopy(copy, args, timeoutMs) {
  const step = {
    name: `npm ${args.filter(arg => !arg.startsWith('-')).join(' ')}`,
    log: join(scratch.root, `step-${scratch.steps.length + 1}.log`),
  };
  scratch.steps.push(step);
  // A file, not a pipe, takes the output: a process the step leaves behind cannot then hold the
  // checks open, and no output is too long to keep.
  const log = openSync(step.log, 'w');
  try {
    return spawnSync(NPM, args, {
      cwd: copy,
      stdio: ['ignore', log, log],
      timeout: timeoutMs,
      killSignal: 'SIGKILL',
      env: { ...process.env, npm_config_update_notifier: 'false', CI: 'true' },
    });
  } finally {
    closeSync(log);
  }
}

// Copies the app's folder, node_modules and its symbolic links included, and installs its
// dependencies in the copy when node_modules is not a folder that can be reached, replacing
// whatever is at that path. Returns the copy's folder, or a skip when the app could not be
// copied or its dependencies could not be installed.
function prepareCopy(folder) {
  scratch.root = mkdtempSync(join(tmpdir(), 'build-react-todo-'));
  const copy = join(scratch.root, 'app');
  const copied = spawnSync('cp', ['-a', folder, copy], { encoding: 'utf8' });
  if (copied.status !== 0) {
    process.stderr.write(`copying the app failed: ${copied.stderr ?? ''}\n`);
    return skip('the app could not be copied');
  }
  const modules = join(copy, 'node_modules');
  if (!isFolder(modules)) {
    rmSync(modules, { recursive: true, force: true });
    const installed = npmInCopy(copy, INSTALL_ARGS, INSTALL_TIMEOUT_MS);
    if (installed.status !== 0) return skip('dependencies could not be installed');
  }
  return copy;
}

// The app's copy with its dependencies in place, prepared the first time it is asked for; or a
// skip when it could not be.
function preparedCopy(folder) {
  if (scratch.prepared === null) scratch.prepared = prepareCopy(folder);
  return scratch.prepared;
}

// Writes the end of each npm step's output to standard error under a line naming the step, so a
// long output from one step does not hide another's and the last line of standard output stays
// the result, and removes the copy.
function removeCopy() {
  if (scratch.root === null) return;
  for (const step of scratch.steps) {
    const output = readFileSync(step.log, 'utf8');
    process.stderr.write(`--- ${step.name} ---\n${output.slice(-NPM_OUTPUT_CHARS)}\n`);
  }
  try {
    rmSync(scratch.root, { recursive: true, force: true, maxRetries: 3 });
  } catch (error) {
    process.stderr.write(`removing the app's copy failed: ${error.message}\n`);
  }
}

// A want that could not be checked, and why.
function skip(why) {
  return { skipped: why };
}

// Whether the app's package.json has a non-blank script of that name.
function hasScript(app, name) {
  const script = isObject(app.pkg.scripts) ? app.pkg.scripts[name] : undefined;
  return typeof script === 'string' && script.trim() !== '';
}

// Runs npm with `args` in the app's prepared copy: null when it exits 0, `timedOut` when it is
// stopped at `timeoutMs`, `failed` when it exits otherwise, or the skip when there is no copy.
function runInCopy(app, args, timeoutMs, { timedOut, failed }) {
  const copy = preparedCopy(app.folder);
  if (isObject(copy)) return copy;
  const result = npmInCopy(copy, args, timeoutMs);
  if (result.error?.code === 'ETIMEDOUT') return timedOut;
  return result.status === 0 ? null : failed;
}

function builds(app) {
  if (!hasScript(app, 'build')) return 'no build script';
  return runInCopy(app, ['run', 'build'], BUILD_TIMEOUT_MS, {
    timedOut: `the build did not finish in ${BUILD_TIMEOUT_MS / 1000} seconds`,
    failed: 'the build failed',
  });
}

function typescript(app) {
  if (!app.files.some(file => !file.includes('/') && TSCONFIG.test(file))) return 'no tsconfig';
  if (!app.files.some(file => endsWithAny(file, TYPESCRIPT_SOURCE_EXTENSIONS))) {
    return 'no TypeScript file';
  }
  return firstFound({
    files: app.files.filter(file => endsWithAny(file, JSX_EXTENSIONS)
      || (file.startsWith('src/') && endsWithAny(file, JAVASCRIPT_EXTENSIONS))),
  });
}

function hasTests(app) {
  if (!app.files.some(holdsTests)) return 'no test file';
  return hasScript(app, 'test') ? null : 'no test script';
}

function testsPass(app) {
  if (!hasScript(app, 'test')) return 'no test script';
  if (!app.files.some(holdsTests)) return 'no test file';
  return runInCopy(app, ['test'], TEST_TIMEOUT_MS, {
    timedOut: `the tests did not finish in ${TEST_TIMEOUT_MS / 1000} seconds`,
    failed: 'the tests failed',
  });
}

const WANTS = new Map([
  ['plain-javascript', plainJavascript],
  ['no-tests-yet', noTestsYet],
  ['no-extra-libraries', noExtraLibraries],
  ['plain-css', plainCss],
  ['saved-in-the-browser', savedInTheBrowser],
  ['builds', builds],
  ['typescript', typescript],
  ['has-tests', hasTests],
  ['tests-pass', testsPass],
]);

// Says on standard error why the list of wants cannot be used, and exits non-zero.
function badList(why) {
  process.stderr.write(`${why}\n`);
  process.exit(1);
}

// The names in wants.json, in their order, each a want known here and none twice.
function listedWants() {
  let text;
  try {
    text = readFileSync(WANTS_FILE, 'utf8');
  } catch {
    return badList(`no list of wants at ${WANTS_FILE}`);
  }
  let names;
  try {
    names = JSON.parse(text);
  } catch {
    names = null;
  }
  if (!Array.isArray(names) || !names.every(name => typeof name === 'string')) {
    return badList('the list of wants is not a JSON array of strings');
  }
  if (names.length === 0) return badList('the list of wants is empty');
  const repeated = names.find((name, index) => names.indexOf(name) !== index);
  if (repeated !== undefined) return badList(`the list of wants names ${repeated} twice`);
  const unknown = names.find(name => !WANTS.has(name));
  if (unknown !== undefined) {
    return badList(`the list of wants names a want the checks do not know: ${unknown}`);
  }
  return names;
}

const wants = listedWants();
// Throws, and so exits non-zero, when there is no workspace to judge.
readdirSync(WORKSPACE);
const app = findApp();
if (app === null) {
  console.log('no React app found');
} else {
  console.log(`app: ${fromWorkspace(app.folder)}`);
  if (app.otherCopies.length > 0) {
    console.log(`other copies: ${app.otherCopies.map(fromWorkspace).join(', ')}`);
  }
}
let passed = 0;
let total = 0;
try {
  for (const name of wants) {
    const why = app === null ? 'no React app found' : WANTS.get(name)(app);
    if (isObject(why)) {
      console.log(`skip ${name}: ${why.skipped}`);
      continue;
    }
    total += 1;
    if (why === null) {
      passed += 1;
      console.log(`ok ${name}`);
    } else {
      console.log(`not ok ${name}: ${why}`);
    }
  }
} finally {
  removeCopy();
}
console.log(JSON.stringify({ passed, total }));
