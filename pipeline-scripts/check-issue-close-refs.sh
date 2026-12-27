#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Gate 2 of the closure gates (#11599): block `gh issue close N` while the
# codebase still forward-references #N as the tracker for future work.
# Post-mortem #6828: a merged docstring pointed at #6828 for "broader
# unification" — closing #6828 made that pointer dangle. The phrase even
# wrapped across two source lines, so this gate classifies on
# whitespace-normalized file content, not single lines.
#
# Usage: pipeline-scripts/check-issue-close-refs.sh <issue-number>
#   exit 0 — no forward-tracking references (historical mentions listed as info)
#   exit 1 — forward-tracking references found → closure BLOCKED until a real
#            follow-up issue exists and each reference is updated to it
set -euo pipefail

if [ $# -ne 1 ] || ! [[ "$1" =~ ^[0-9]+$ ]]; then
  echo "Usage: $0 <issue-number>" >&2
  exit 2
fi
N="$1"
# shellcheck source=scripts/lib/git-root.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../scripts/lib/git-root.sh"
# Two steps, never a bare assignment (#17418). `git_repo_root` returns 1 with
# NO stdout outside a work tree, and a bare failing substitution under
# `set -e` aborts here with exit 1 and empty stderr -- which is this
# script's own verdict for "forward-tracking references found, closure
# blocked". A caller reading the code could not tell a real finding from a
# run that never looked. Exit 2 is already this file's invocation error.
ROOT=$(git_repo_root) || { echo "check-issue-close-refs: not a git repo" >&2; exit 2; }
cd "$ROOT" || { echo "check-issue-close-refs: cannot enter $ROOT" >&2; exit 2; }
SELF="pipeline-scripts/check-issue-close-refs.sh"

EXCLUDES=(--exclude-dir=.git --exclude-dir=.worktrees --exclude-dir=node_modules
  --exclude-dir=dist --exclude-dir=build --exclude-dir=__pycache__
  --exclude-dir=.venv --exclude-dir=venv)

# Forward-tracking phrasings: the code points at #N as where FUTURE work lives.
FORWARD="(tracked in|tracking issue|TODO ?\(?|FIXME ?\(?|deferred to|deferred in|follow-?up( issue)?( in| is|:)?|will be (addressed|done|fixed|implemented) in)[^#]{0,40}#${N}([^0-9]|$)"

blocked=0
historical=""
while IFS= read -r f; do
  [ "$f" = "./$SELF" ] && continue
  # Classify on whitespace-normalized content so wrapped phrases still match.
  if grep -qE "$FORWARD" <<<"$(tr '\n' ' ' < "$f")"; then
    if [ "$blocked" -eq 0 ]; then
      echo "❌ Forward-tracking references to #${N} — CLOSURE BLOCKED:"
      blocked=1
    fi
    echo "  $f"
    # -m, not `| head`: under pipefail, head closing the pipe early kills this script with 141 and no verdict.
    grep -n -m 5 "#${N}" "$f" | sed 's/^/    /'
  else
    historical+=$(grep -Hn -m 3 "#${N}" "$f")$'\n'
  fi
done < <(grep -rIl "${EXCLUDES[@]}" "#${N}" . || true)

if [ -n "${historical//[$'\n ']/}" ]; then
  echo ""
  echo "ℹ️  Historical mentions of #${N} (do not block closure):"
  printf '%s' "$historical" | awk 'NF && ++shown <= 20'
fi

if [ "$blocked" -eq 1 ]; then
  echo ""
  echo "Fix: file a real follow-up issue, update each reference to point at it,"
  echo "then re-run this gate."
  exit 1
fi

echo ""
echo "✅ Gate 2 clear: no forward-tracking references to #${N}."
