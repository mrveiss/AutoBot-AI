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

full() {
  echo "STACK_SELECTION=false" >> "$env_file"
  echo "::notice::stack test selection: whole suite ($1)"
  exit 0
}

[ -n "${base//0/}" ] || full "no base commit"
args=(stack --base "$base" --head HEAD)
[ -n "$ordinal" ] && args+=(--ordinal "$ordinal")
python pipeline-scripts/targeted_tests.py "${args[@]}" > "$out" || full "selector exited non-zero"
if [ "$(head -n 1 "$out")" = "FULL" ]; then
  full "selector: FULL"
fi
echo "STACK_SELECTION=true" >> "$env_file"
echo "::notice::stack test selection: $(grep -c . "$out") test file(s) plus repo_tests/"
