#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Find the green stack run that already verified this push's tree (#22979). Contract: action.yml next to this file;
# repo_tests/verified_tree_carry_test.py drives this script against a fake `gh` and a real git repository.
#
# A push to main lands a tree the stack run already tested (stack-land merges the stack's pull requests one by one,
# and each merge pushes main). The rule, and only this rule, lets the push carry that verdict:
#   the push's tree equals the tree of the TIP of, or of a first-parent commit introduced by, a stack/* branch whose
#   ci.yml run at the tip concluded success. The match is reported as `tip` (the run tested exactly this tree) or
#   `intermediate` (a mid-landing main commit: the run tested only its tip, so this tree was never tested on its own).
#   Both carry green so main is not noisy; only `tip` is releasable (the `release-eligible` status, #22979).
# FAILS CLOSED: any unreadable fact (event, tree, run list, git history) leaves `source-run` EMPTY, and an empty
# source-run means every gate runs. The script never exits non-zero: a broken lookup must cost CI time, never block it.
#
# Inputs (env): EVENT_NAME, REF, SHA (the pushed commit), REPO, MAX_RUNS (default 10), MAX_COMMITS (default 50),
# GITHUB_OUTPUT. `gh` reads GH_TOKEN. Output: source-run (a run id, or empty) and match (tip | intermediate, or empty).
set -uo pipefail

emit() { printf 'source-run=%s\nmatch=%s\n' "$1" "$2" >> "${GITHUB_OUTPUT}"; }
none() { echo "verified-tree: $* -- every gate runs"; emit "" ""; exit 0; }

[ "${EVENT_NAME:-}" = "push" ] && [ "${REF:-}" = "refs/heads/main" ] || none "not a push to main"
: "${SHA:?}" "${REPO:?}"
MAX_RUNS="${MAX_RUNS:-10}"
MAX_COMMITS="${MAX_COMMITS:-50}"

tree="$(git rev-parse "${SHA}^{tree}" 2>/dev/null)" || none "cannot read the tree of ${SHA}"
runs="$(gh api "repos/${REPO}/actions/workflows/ci.yml/runs?event=workflow_dispatch&status=success&per_page=30" \
  --jq '.workflow_runs[] | select(.conclusion == "success" and (.head_branch | startswith("stack/")))
        | "\(.id) \(.head_sha)"' 2>/dev/null)" || none "cannot list the green stack runs"
[ -n "${runs}" ] || none "no green stack run"

# The commits one stack run introduced: its tip plus the first-parent chain down to the merge base with this push.
stack_trees() {
  local tip="$1" base
  git cat-file -e "${tip}^{commit}" 2>/dev/null || return 1
  echo "tip $(git rev-parse "${tip}^{tree}")" || return 1
  base="$(git merge-base "${tip}" "${SHA}" 2>/dev/null)" || return 0
  git rev-list --first-parent --max-count="${MAX_COMMITS}" --format=%T \
    "${base}..${tip}" 2>/dev/null | grep -v '^commit ' | sed 's/^/intermediate /'
}

n=0
while read -r id tip; do
  [ -n "${id}" ] || continue
  n=$((n + 1)); [ "${n}" -le "${MAX_RUNS}" ] || break
  trees="$(stack_trees "${tip}")"   # captured, not piped: `grep -q` closing the pipe early fails it under pipefail
  match=""
  if printf '%s\n' "${trees}" | grep -qx "tip ${tree}"; then match=tip
  elif printf '%s\n' "${trees}" | grep -qx "intermediate ${tree}"; then match=intermediate; fi
  if [ -n "${match}" ]; then
    echo "verified-tree: tree ${tree} matches green stack run ${id} (tip ${tip}) as ${match} -- gates carry its verdict"
    emit "${id}" "${match}"
    exit 0
  fi
done <<< "${runs}"
none "no green stack run covers tree ${tree}"
