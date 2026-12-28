#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Stack-run test selection (#23551). Runs the shared selector (pipeline-scripts/targeted_tests.py stack) over the
# stack's diff and records the answer for the python-suite steps that follow:
#
#   stack_selection.sh <base-sha> <stack-ordinal> <selection-file>
#
# Writes the selected test paths (one per line) to <selection-file> and `STACK_SELECTION=true` to $GITHUB_ENV, or
# `STACK_SELECTION=false` when the whole suite must run (the selector said FULL, no base was given, the selector
# failed). Every ambiguity is FULL: a stack never runs fewer tests because the selector could not decide.
# TEST_SELECTION_FULL_EVERY (repo variable; empty = default 5) makes every N-th stack a full run.
set -uo pipefail

base="${1:-}"
ordinal="${2:-}"
out="${3:?selection file}"
env_file="${GITHUB_ENV:-/dev/null}"

# #23643: the run's mode, once per run (shard 1), so the scope is never silent.
summary() {
  [ "${STACK_SUMMARY_SHARD:-1}" = 1 ] || return 0
  echo "Stack test selection: $1" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
}

full() {
  echo "STACK_SELECTION=false" >> "$env_file"
  summary "full ($1)"
  echo "::notice::stack test selection: whole suite ($1)"
  exit 0
}

[ -n "${base//0/}" ] || full "no base commit"
args=(stack --base "$base" --head HEAD)
[ -n "$ordinal" ] && args+=(--ordinal "$ordinal")
python pipeline-scripts/targeted_tests.py "${args[@]}" > "$out" 2> "$out.log" || { cat "$out.log" >&2; full "selector exited non-zero"; }
cat "$out.log" >&2
if [ "$(head -n 1 "$out")" = "FULL" ]; then
  reason=$(sed -n 's/^FULL: //p' "$out.log" | head -n 1)  # the selector's stated trigger
  full "selector: ${reason:-FULL}"
fi
echo "STACK_SELECTION=true" >> "$env_file"
count=$(grep -c . "$out")
echo "::notice::stack test selection: ${count} test file(s) plus repo_tests/"
summary "scoped ${count} test file(s) plus repo_tests/"
