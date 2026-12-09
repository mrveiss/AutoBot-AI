#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Find the green stack run that already verified this push's tree (#22979). Contract: action.yml next to this file;
# repo_tests/verified_tree_carry_test.py drives this script against a fake `gh` and a real git repository.
#
# No CI runs on a push to main (owner rule 2026-12-09): the stack run IS the verification, and a push to main only
# reads which stack run it was. A push to main lands a tree the stack run already tested (stack-land merges the
# stack's pull requests one by one, and each merge pushes main). The rule, and only this rule, names that run:
#   the push's tree equals the tree of the TIP of, or of a first-parent commit introduced by, a stack/* branch whose
#   ci.yml run at the tip concluded success. The match is reported as `tip` (the run tested exactly this tree) or
#   `intermediate` (a mid-landing main commit: the run tested only its tip, so this tree was never tested on its own).
#   Only `tip` is releasable (the `release-eligible` status, release-eligible.yml, #22979).
# FAILS CLOSED: any unreadable fact (event, tree, run list, git history) leaves `source-run` EMPTY, and an empty
# source-run is not releasable. The script never exits non-zero: the caller publishes the verdict.
#
# Inputs (env): GITHUB_WORKSPACE (scripts/lib/retry.sh), EVENT_NAME, REF, SHA (the pushed commit), REPO, MAX_RUNS (default 10),
# MAX_COMMITS (default 50), GITHUB_OUTPUT. `gh` reads GH_TOKEN. Output: source-run (a run id, or empty), match
# (tip | intermediate, or empty).
set -uo pipefail
# retry_gh (#22828): the calling job checks out scripts/lib. A missing lib leaves the lookup failing, which fails closed.
source "$GITHUB_WORKSPACE/scripts/lib/retry.sh"

emit() {
  printf 'source-run=%s\nmatch=%s\n' "$1" "$2" >> "${GITHUB_OUTPUT}"
}
none() { echo "verified-tree: $* -- no stack run verified this tree"; emit "" ""; exit 0; }

[ "${EVENT_NAME:-}" = "push" ] && [ "${REF:-}" = "refs/heads/main" ] || none "not a push to main"
: "${SHA:?}" "${REPO:?}"
MAX_RUNS="${MAX_RUNS:-10}"
MAX_COMMITS="${MAX_COMMITS:-50}"

tree="$(git rev-parse "${SHA}^{tree}" 2>/dev/null)" || none "cannot read the tree of ${SHA}"

# "<id> <head_sha>" lines of the green runs of one workflow; $2 is the jq head_branch condition.
green_runs() {
  retry_gh api "repos/${REPO}/actions/workflows/$1/runs?status=success&per_page=30" \
    --jq ".workflow_runs[] | select(.conclusion == \"success\" and ($2)) | \"\\(.id) \\(.head_sha)\"" 2>/dev/null
}

# The commits one stack run introduced: its tip plus the first-parent chain down to the merge base with this push.
stack_trees() {
  local tip="$1" base
  git cat-file -e "${tip}^{commit}" 2>/dev/null || return 1
  echo "tip $(git rev-parse "${tip}^{tree}")" || return 1
  base="$(git merge-base "${tip}" "${SHA}" 2>/dev/null)" || return 0
  git rev-list --first-parent --max-count="${MAX_COMMITS}" --format=%T \
    "${base}..${tip}" 2>/dev/null | grep -v '^commit ' | sed 's/^/intermediate /'
}

# Sets run_id and match for the green stack ci.yml run covering this tree; both empty otherwise. A tip match anywhere in
# the bounded run list wins over an intermediate one (another run tested this exact tree), so an intermediate match is
# only remembered while the search goes on.
find_stack_match() {
  local runs id tip trees n=0 mid_id=""
  run_id=""; match=""
  runs="$(green_runs ci.yml '.head_branch | startswith("stack/")')" || { echo "verified-tree: no run list"; return; }
  while read -r id tip; do
    [ -n "${id}" ] || continue
    n=$((n + 1)); [ "${n}" -le "${MAX_RUNS}" ] || break
    trees="$(stack_trees "${tip}")"   # captured and matched by `case`: no producer|quiet-grep pipe under pipefail
    case $'\n'"${trees}"$'\n' in
      *$'\n'"tip ${tree}"$'\n'*) run_id="${id}"; match=tip; return ;;
      *$'\n'"intermediate ${tree}"$'\n'*) [ -n "${mid_id}" ] || mid_id="${id}" ;;
    esac
  done <<< "${runs}"
  [ -z "${mid_id}" ] || { run_id="${mid_id}"; match=intermediate; }
}

find_stack_match
[ -n "${match}" ] && echo "verified-tree: tree ${tree} matches green stack run ${run_id} as ${match}"
emit "${run_id}" "${match}"
