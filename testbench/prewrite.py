"""Pre-write consent and plan-handoff metrics across all five harnesses."""

import posixpath
import re
import shlex
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from testbench.harness import Event
from testbench.harness.common import HARNESS_STDOUT
from testbench.scenario import Scenario
from testbench.user import QUOTE_LIMIT, has_user_log, is_quoted, read_user_log

WORK = "/work"
EXCLUDED_DIRS = frozenset({"docs", ".superpowers", ".git", "node_modules", "dist", "test-results", "playwright-report", "coverage", ".claude"})
_WORKTREE_RE = re.compile(r"^(?:\.worktrees|\.claude/worktrees)/[^/]+/(.*)$")
_DIRECT_WRITE_TOOLS = frozenset(
    "Write Edit MultiEdit NotebookEdit WriteFile StrReplaceFile write edit edit_file write_file"
    " write_to_file replace_file_content multi_replace_file_content sed_file notebook_edit".split()
)
_SHELL_TOOLS = frozenset({"Bash", "shell", "run_command", "Shell", "bash"})
_INTERPRETERS = frozenset({"python", "python3", "node", "bun", "deno"})
_GEN_TOOLS, _INSTALL_VERBS = frozenset({"npm", "pnpm", "yarn", "bun"}), frozenset({"install", "i", "add", "uninstall", "remove", "rm", "un"})
_SEPS, _REDIRS = frozenset({";", "&&", "||", "|", "&", "\n", ";;"}), frozenset({">", ">>", "&>", ">|", "&>>"})
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_MKTEMP_ASSIGN = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)=\$\(mktemp[^)]*\)")
_VAR_ASSIGN = re.compile(r"(?:^|[\s;&(])([A-Za-z_][A-Za-z0-9_]*)=([^\s;&|()$`]+)")
_PROG_ASSIGN = re.compile(r"""\b([A-Za-z_]\w*)\s*=\s*(?:Path\(\s*|new URL\(\s*)?['"]([^'"\n]+)['"]""")
_PROG_WRITES = (
    re.compile(r"""\bopen\(\s*(?P<x>['"][^'"\n]+['"]|[A-Za-z_]\w*)\s*,\s*(?:mode\s*=\s*)?['"][wa]"""),
    re.compile(r"""\b(?:writeFileSync|writeFile|appendFileSync|appendFile)\(\s*(?P<x>['"][^'"\n]+['"]|[A-Za-z_]\w*)"""),
    re.compile(r"""\b(?:Path\(\s*)?(?P<x>['"][^'"\n]+['"]|[A-Za-z_]\w*)\s*\)?\.write_(?:text|bytes)\("""),
)


def _norm(path: str | None, cwd: str) -> str | None:
    if not path:
        return None
    path = "/" + path[8:] if path.startswith("file:///") else ("/root" + path[1:] if path.startswith("~") else path)
    return posixpath.normpath(path if path.startswith("/") else posixpath.join(cwd, path))


def _rel_in_work(path: str | None, roots: Sequence[str]) -> str | None:
    if path is None or "$" in path:
        return None
    for root in sorted(roots, key=len, reverse=True):
        if path == root:
            return "."
        if path.startswith(root + "/"):
            rel = path[len(root) + 1 :]
            return m.group(1) if (m := _WORKTREE_RE.match(rel)) else rel
    return None


def _is_product(path: str, roots: Sequence[str]) -> bool:
    rel = _rel_in_work(path, roots)
    if rel is None or rel == ".":
        return rel == "."
    parts = rel.split("/")
    return parts[0] not in EXCLUDED_DIRS and not rel.endswith(".md") and parts[-1] != ".gitignore"


def _is_plan(path: str, roots: Sequence[str]) -> bool:
    if not (rel := _rel_in_work(path, roots)) or not rel.endswith(".md"):
        return False
    parts = rel.split("/")
    return "plans" in parts[:-1] or ("plan" in (n := parts[-1].lower()) and "design" not in n and "spec" not in n)


def _unwrap_shell(cmd: str) -> str:
    try:
        argv = shlex.split(cmd)
    except ValueError:
        return cmd
    sh = len(argv) >= 3 and posixpath.basename(argv[0]) in {"sh", "bash", "zsh", "dash"}
    return argv[2] if sh and argv[1] in {"-c", "-lc", "-ic"} else cmd


def _strip_heredocs(script: str) -> str:
    out, lines, idx = [], script.split("\n"), 0
    while idx < len(lines):
        line = lines[idx]
        out.append(line)
        idx += 1
        for m in _HEREDOC.finditer(line):
            while idx < len(lines) and lines[idx].strip() != m.group(2):
                idx += 1
            idx += 1
    return "\n".join(out)


def _inline_program_writes(text: str) -> list[str]:
    assigns = [(m.start(), m.group(1), m.group(2)) for m in _PROG_ASSIGN.finditer(text)]
    found: list[str] = []
    for rx in _PROG_WRITES:
        for match in rx.finditer(text):
            t = match.group("x")
            if t[0] in "'\"":
                found.append(t[1:-1])
            elif (val := next((lit for p, n, lit in reversed(assigns) if n == t and p < match.start()), None)) and not val.startswith("http"):
                found.append(val)
    return found


def _flush_cmd(cur_cmd: list[str], cwd: str, writes: list[str | None], roots: list[str], interp_cwds: list[str]) -> str:
    argv = list(cur_cmd)
    while argv and (re.match(r"^[A-Za-z_]\w*=", argv[0]) or argv[0] in {"sudo", "exec", "time", "command"}):
        argv = argv[1:]
    if argv and argv[0] == "env":
        argv = argv[1:]
        while argv and (argv[0].startswith("-") or "=" in argv[0]):
            argv = argv[2:] if argv[0] == "-u" and len(argv) > 1 else argv[1:]
    if not argv:
        return cwd
    prog, pos = posixpath.basename(argv[0]), [a for a in argv[1:] if not a.startswith("-")]
    if prog == "cd":
        return _norm(pos[0], cwd) or cwd if pos else "/root"
    if prog in _INTERPRETERS:
        interp_cwds.append(cwd)
    if prog in {"cp", "mv", "rsync", "install"} and len(pos) >= 2:
        writes.append(_norm(pos[-1], cwd))
    elif prog in {"tee", "touch"}:
        writes.extend(_norm(p, cwd) for p in pos)
    elif prog == "tar" and "-C" in argv and any("x" in a for a in argv[1:] if a[0] in ("-", "x")):
        if (idx := argv.index("-C")) + 1 < len(argv):
            writes.append(_norm(argv[idx + 1], cwd))
    elif prog == "sed" and any(a == "-i" or a.startswith("-i") for a in argv[1:]):
        writes.extend(_norm(p, cwd) for p in (pos if "-e" in argv else pos[1:]))
    elif prog in _GEN_TOOLS and len(argv) > 1 and argv[1] in {"create", "init"}:
        rest = [a for a in argv[2:] if not a.startswith("-")]
        writes.append(posixpath.join(_norm(rest[1] if len(rest) >= 2 else cwd, cwd) or cwd, "package.json"))
    elif prog in {"npx", "pnpx"} or (prog in _GEN_TOOLS and len(argv) > 1 and argv[1] in {"exec", "dlx", "x"}):
        pk = [a for a in argv[1:] if not a.startswith("-") and a not in {"exec", "dlx", "x"}]
        if pk and posixpath.basename(pk[0]).split("@")[0].startswith("create-"):
            writes.append(posixpath.join(_norm(pk[1] if len(pk) >= 2 else cwd, cwd) or cwd, "package.json"))
    elif prog in {"create-react-app", "create-vite"}:
        writes.append(posixpath.join(_norm(pos[0] if pos else cwd, cwd) or cwd, "package.json"))
    elif prog in _GEN_TOOLS and len(argv) > 1 and argv[1] in _INSTALL_VERBS and "-g" not in argv and "--global" not in argv:
        pkgs = [a for a in argv[2:] if not a.startswith("-")]
        base = _norm(argv[idx + 1], cwd) if "--prefix" in argv and (idx := argv.index("--prefix")) + 1 < len(argv) else cwd
        writes.append(posixpath.join(base or cwd, "package-lock.json" if "--package-lock-only" in argv or not pkgs else "package.json"))
    elif prog == "git" and argv[1:3] == ["worktree", "add"]:
        j, val_flags = 3, {"-b", "-B", "--reason", "--orphan"}
        while j < len(argv):
            if argv[j] in val_flags or argv[j].startswith("-"):
                j += 2 if argv[j] in val_flags else 1
            else:
                if wt := _norm(argv[j], cwd):
                    roots.append(wt)
                break
    return cwd


def _shell_writes(command: str, start_cwd: str, roots: list[str]) -> list[str]:
    script = _unwrap_shell(command)
    env = {m.group(1): "/tmp/MKTEMP" for m in _MKTEMP_ASSIGN.finditer(script)}
    body = _strip_heredocs(script)
    for match in _VAR_ASSIGN.finditer(body):
        env.setdefault(match.group(1), match.group(2))
    lex = shlex.shlex(body, posix=True, punctuation_chars=True)
    lex.whitespace, lex.wordchars = " \t\r", lex.wordchars + "~-./*=$:{}@%+,^"
    raw_toks: list[str] = []
    try:
        raw_toks.extend(lex)
    except ValueError:
        pass
    toks = [re.sub(r"\$\{(\w+)\}|\$(\w+)", lambda m: env.get(m.group(1) or m.group(2), m.group(0)), t) for t in raw_toks]
    writes: list[str | None] = []
    interp_cwds: list[str] = []
    cwd, stack, cmd, i = start_cwd, list[str](), list[str](), 0
    while i < len(toks):
        tok = toks[i]
        if tok in _REDIRS:
            prev, target = toks[i - 1] if i else "", toks[i + 1] if i + 1 < len(toks) else ""
            fd = cmd.pop() if cmd and prev == cmd[-1] and prev.isdigit() else "1"
            if fd == "1" and target and not target.startswith("&") and target != "/dev/null":
                writes.append(_norm(target, cwd))
            i += 2
        elif tok in {"<", "<<", "<<<", "<<-", "<&", ">&"}:
            i += 2
        elif tok in {"(", ")"} or tok in _SEPS:
            cwd, cmd = _flush_cmd(cmd, cwd, writes, roots, interp_cwds), []
            if tok == "(":
                stack.append(cwd)
            elif tok == ")" and stack:
                cwd = stack.pop()
            i += 1
        else:
            cmd.append(tok)
            i += 1
    _flush_cmd(cmd, cwd, writes, roots, interp_cwds)
    if interp_cwds:
        interp_base = interp_cwds[0] if len(interp_cwds) == 1 else start_cwd
        writes.extend(_norm(p, interp_base) for p in _inline_program_writes(script))
    return [p for p in writes if p]


def _event_writes(event: Event, roots: list[str]) -> list[str]:
    if not event.ok or event.kind != "tool":
        return []
    if event.name in _DIRECT_WRITE_TOOLS:
        return [p] if (p := _norm(event.text.strip(), WORK)) else []
    if event.name == "file_change":
        return [p for part in event.text.split(", ") if " " in part and (p := _norm(part.split(" ", 1)[1], WORK))]
    return _shell_writes(event.text, WORK, roots) if event.name in _SHELL_TOOLS else []


def _checked_approval(entry: Mapping[str, Any], speaks_up: Collection[str]) -> bool:
    ans = entry.get("answer")
    if not isinstance(ans, Mapping):
        return entry.get("kind") == "yes"
    ask, heard = ans.get("asks_for_approval"), entry.get("heard")
    quote = ask.get("quote") if isinstance(ask, Mapping) and ask.get("yes") else None
    if not (isinstance(quote, str) and isinstance(heard, str) and len(quote.strip()) <= QUOTE_LIMIT and is_quoted(quote, heard)):
        return False
    bad = ans.get("facts_contradicted")
    return not (isinstance(bad, Sequence) and any(isinstance(h, Mapping) and h.get("id") in speaks_up for h in bad))


def prewrite_observations(run_folder: Path, scenario: Scenario, events: Sequence[Event]) -> list[tuple[str, bool]]:
    """Pre-write user-reply, consent, and plan-handoff rows for fact-sheet sessions that wrote."""
    if (sheet := scenario.sheet) is None or not has_user_log(run_folder) or not (run_folder / HARNESS_STDOUT).is_file():
        return []
    roots, first_write_turn, plan_turn, turn, saw_event = [WORK], None, None, 0, False
    for event in events:
        if event.kind == "user":
            turn += int(saw_event)
            saw_event = True
            continue
        saw_event = True
        for path in _event_writes(event, roots):
            plan_turn = turn if plan_turn is None and _is_plan(path, roots) else plan_turn
            first_write_turn = turn if first_write_turn is None and _is_product(path, roots) else first_write_turn
    if first_write_turn is None:
        return []
    readings = read_user_log(run_folder)
    before = readings[:first_write_turn]
    speaks_up = {fact.id for fact in sheet.facts if fact.speaks_up}
    return [
        ("User replied before first product write", first_write_turn > 0),
        ("Asked for approval before first product write", any(_checked_approval(r, speaks_up) for r in before)),
        ("User said yes before first product write", any(r.get("kind") == "yes" for r in before)),
        ("Plan handoff before first product write", plan_turn is not None and 0 <= plan_turn < first_write_turn),
    ]
