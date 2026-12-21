#!/usr/bin/env bash
# Start a batch on a remote Linux host in a detached tmux session named tb-BATCH_NAME (tmux
# does not allow dots in session names, so each dot becomes an underscore), which runs
# `testbench run`, then `grade`, then `readout`, then `page`, each only if the one before
# succeeded, and appends all their output to $APPLIANCE_ROOT/testbench-runs/BATCH_NAME.log.
# They run with PYTHONUNBUFFERED=1, so the log shows each run's line as the run finishes.
# It refuses when a session of that name already exists, before syncing, so a refused start
# never rewrites files under a running batch. Then it runs scripts/appliance-sync.sh, pushes
# any batch-referenced Superpowers commits to the host's bare mirror under
# refs/testbench/<sha>, and checks again as it starts the session.
#
# Required env:
#   APPLIANCE_TARGET     SSH destination (e.g. runner@eval-host)
#   APPLIANCE_KEYS_FILE  Remote path to the provider keys file
# Optional env:
#   APPLIANCE_ROOT       Parent directory on the host (default: /srv/eval)
#   APPLIANCE_UV         Path to uv on the host (default: ~/.local/bin/uv)
set -euo pipefail

safe_name='^[A-Za-z0-9._-]+$'
safe_target='^[A-Za-z0-9._][A-Za-z0-9._@-]*$'
safe_root='^/[A-Za-z0-9._/-]+$'
safe_path='^[A-Za-z0-9._/~][A-Za-z0-9._/~-]*$'

usage() {
  echo "usage: $0 BATCH_NAME  (letters, digits, '.', '_' and '-' only)" >&2
  exit 2
}

[[ $# -eq 1 ]] || usage
name=$1
[[ $name =~ $safe_name ]] || usage

target=${APPLIANCE_TARGET:-}
keys_file=${APPLIANCE_KEYS_FILE:-}
root=${APPLIANCE_ROOT:-/srv/eval}
uv='~/.local/bin/uv'
if [[ -n ${APPLIANCE_UV+x} ]]; then
  uv=$APPLIANCE_UV
fi

if [[ -z $target || ! $target =~ $safe_target ]]; then
  echo "$0: APPLIANCE_TARGET must be set to a safe SSH target (e.g. runner@eval-host)" >&2
  exit 2
fi
if [[ -z $keys_file || ! $keys_file =~ $safe_path ]]; then
  echo "$0: APPLIANCE_KEYS_FILE must be set to a safe remote path" >&2
  exit 2
fi
while [[ $root != / && $root == */ ]]; do
  root=${root%/}
done
if [[ $root == / || ! $root =~ $safe_root || "$root/" == *"//"* || "$root/" == *"/./"* || "$root/" == *"/../"* ]]; then
  echo "$0: APPLIANCE_ROOT must be a non-root absolute path without unsafe characters" >&2
  exit 2
fi
if [[ -z $uv || ! $uv =~ $safe_path ]]; then
  echo "$0: APPLIANCE_UV must be a safe executable path" >&2
  exit 2
fi

repo_dir=$root/testbench
runs_root=$root/testbench-runs
cache_root=$root/testbench-cache
sp_remote=$cache_root/superpowers.git

script_dir=$(dirname "$0")
batch=batches/$name.toml
batch_path="$script_dir/../$batch"
if [[ ! -f "$batch_path" ]]; then
  echo "$0: there is no batch file $batch" >&2
  exit 1
fi

py="$script_dir/../.venv/bin/python3"
if [[ ! -x "$py" ]]; then
  py=python3
fi

raw_commits=$("$py" -I -c '
import re, sys
try:
    import tomllib
except ModuleNotFoundError:
    sys.exit("need Python 3.11+ with tomllib (.venv/bin/python3 or python3 on PATH)")
path, batch_rel = sys.argv[1], sys.argv[2]
try:
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
except (OSError, tomllib.TOMLDecodeError) as error:
    sys.exit(f"{batch_rel}: {error}")
arms = cfg.get("arms", [])
if not isinstance(arms, list):
    sys.exit(f"{batch_rel}: arms must be a list of tables")
seen = set()
for arm in arms:
    if not isinstance(arm, dict):
        sys.exit(f"{batch_rel}: each arm entry must be a table")
    if "superpowers" not in arm:
        continue
    val = arm["superpowers"]
    arm_name = arm.get("name", "<unnamed>")
    if not isinstance(val, str) or not re.fullmatch(r"[0-9a-f]{40}", val):
        sys.exit(
            f"{batch_rel}: arm {arm_name!r}: superpowers must be a 40-char lowercase hex commit SHA, got {val!r}"
        )
    if val not in seen:
        seen.add(val)
        print(val)
' "$batch_path" "$batch")

commits=()
while IFS= read -r sha; do
  if [[ -n "$sha" ]]; then
    commits+=("$sha")
  fi
done <<< "$raw_commits"

if [[ ${#commits[@]} -gt 0 ]]; then
  sp_repo=${TESTBENCH_SUPERPOWERS_REPO-$script_dir/../../superpowers}
  if [[ -z "$sp_repo" || ! -d "$sp_repo" ]]; then
    echo "$0: superpowers repo directory not found: ${sp_repo:-<empty>}" >&2
    exit 1
  fi
  for sha in "${commits[@]}"; do
    obj_type=$(git -C "$sp_repo" cat-file -t "$sha" 2>/dev/null || true)
    if [[ "$obj_type" != "commit" ]]; then
      echo "$0: commit $sha not found in $sp_repo (got ${obj_type:-missing})" >&2
      exit 1
    fi
  done
fi

session=tb-${name//./_}
refuse_if_running="if tmux has-session -t '=$session' 2>/dev/null; then
  echo 'a tmux session named $session already exists on the remote host' >&2
  exit 1
fi"

ssh "$target" "$refuse_if_running"

APPLIANCE_TARGET="$target" APPLIANCE_ROOT="$root" "$script_dir/appliance-sync.sh"

if [[ ${#commits[@]} -gt 0 ]]; then
  refspecs=()
  for sha in "${commits[@]}"; do
    refspecs+=("$sha:refs/testbench/$sha")
  done
  git -C "$sp_repo" push -q --no-verify --no-follow-tags \
    "$target:$sp_remote" "${refspecs[@]}"
fi

batch_commands="PYTHONUNBUFFERED=1 $uv run testbench run $batch --runs-root $runs_root\
 --keys-file $keys_file\
 --superpowers-repo $sp_remote\
 --cache-root $cache_root\
 && PYTHONUNBUFFERED=1 $uv run testbench grade $batch --runs-root $runs_root\
 && PYTHONUNBUFFERED=1 $uv run testbench readout $batch --runs-root $runs_root\
 && PYTHONUNBUFFERED=1 $uv run testbench page $batch --runs-root $runs_root"
session_command="cd $repo_dir && { $batch_commands; } >> $runs_root/$name.log 2>&1"

ssh "$target" "$refuse_if_running
tmux new-session -d -s '$session' '$session_command'"

echo "started tmux session $session on $target; log: $runs_root/$name.log"
