#!/usr/bin/env bash
# Copy this repository to a remote Linux host, leaving out git, local runs, caches, editor
# files and key files (keys never travel from the laptop to the host). Excluded paths on the
# host are kept, so its own .venv, runs and caches survive --delete.
#
# Required env:
#   APPLIANCE_TARGET  SSH destination (e.g. runner@eval-host)
# Optional env:
#   APPLIANCE_ROOT    Parent directory on the host (default: /srv/eval)
set -euo pipefail

safe_target='^[A-Za-z0-9._][A-Za-z0-9._@-]*$'
safe_root='^/[A-Za-z0-9._/-]+$'

target=${APPLIANCE_TARGET:-}
root=${APPLIANCE_ROOT:-/srv/eval}

if [[ -z $target || ! $target =~ $safe_target ]]; then
  echo "$0: APPLIANCE_TARGET must be set to a safe SSH target (e.g. runner@eval-host)" >&2
  exit 2
fi

while [[ $root != / && $root == */ ]]; do
  root=${root%/}
done
if [[ $root == / || ! $root =~ $safe_root || "$root/" == *"//"* || "$root/" == *"/./"* || "$root/" == *"/../"* ]]; then
  echo "$0: APPLIANCE_ROOT must be a non-root absolute path without unsafe characters" >&2
  exit 2
fi

cd "$(dirname "$0")/.."
exec rsync -a --delete \
  --exclude .git --exclude runs --exclude .venv --exclude .cache \
  --exclude .DS_Store --exclude .superpowers --exclude __pycache__ \
  --exclude .pytest_cache --exclude .mypy_cache --exclude .ruff_cache \
  --exclude '.env*' --exclude '*.env' \
  ./ "$target:$root/testbench/"
