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
# Inputs (env): GITHUB_WORKSPACE (scripts/lib/retry.sh), EVENT_NAME, REF, SHA (the pushed commit), REPO, MAX_RUNS (default 10), MAX_COMMITS (default 50),
# EQUIV_WORKFLOW + EQUIV_JOB (the job that does the work; both needed for an equivalent-run), BASE_SENSITIVE (true: the
# work reads the push's base, so an equal tree never stands in for it; only an intermediate commit skips),
# GITHUB_OUTPUT. `gh` reads GH_TOKEN. Output: source-run (a run id, or empty), match
# (tip | intermediate, or empty), skip, equivalent-run.
set -uo pipefail
# retry_gh (#22828): the calling job checks out scripts/lib. A missing lib leaves the lookup failing, which fails closed.
source "$GITHUB_WORKSPACE/scripts/lib/retry.sh"

emit() {
  printf 'source-run=%s\nmatch=%s\nskip=%s\nequivalent-run=%s\n' "$1" "$2" "${3:-false}" "${4:-}" >> "${GITHUB_OUTPUT}"
}
none() { echo "verified-tree: $* -- every gate runs"; emit "" ""; exit 0; }

[ "${EVENT_NAME:-}" = "push" ] && [ "${REF:-}" = "refs/heads/main" ] || none "not a push to main"
: "${SHA:?}" "${REPO:?}"
MAX_RUNS="${MAX_RUNS:-10}"
MAX_COMMITS="${MAX_COMMITS:-50}"
EQUIV_WORKFLOW="${EQUIV_WORKFLOW:-}"
EQUIV_JOB="${EQUIV_JOB:-}"
BASE_SENSITIVE="${BASE_SENSITIVE:-false}"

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

# True when the run's work job (EQUIV_JOB) concluded success: a run whose jobs all skipped covered nothing.
work_job_green() {
  local ok
  ok="$(retry_gh api "repos/${REPO}/actions/runs/$1/jobs?per_page=100" \
    --jq "[.jobs[] | select(.name == \"${EQUIV_JOB}\" and .conclusion == \"success\")] | length" \
    2>/dev/null)" || return 1
  [ "${ok:-0}" -ge 1 ] 2>/dev/null
}

# Sets equiv_id: a green push or scheduled run of EQUIV_WORKFLOW on main, whose head tree is this tree and whose work
# job concluded success. A PR-dispatched run tested a PR diff, not this tip. At most MAX_RUNS runs and one jobs call
# per same-tree candidate are made; any lookup error leaves equiv_id empty, so the workflow runs.
find_equivalent() {
  local runs id sha n=0
  equiv_id=""
  [ -n "${EQUIV_WORKFLOW}" ] && [ -n "${EQUIV_JOB}" ] || return 0
  # A work job whose verdict depends on the push's base (a ratchet floor read from the preceding commit) is not the same
  # work for an equal tree reached from a different base: never reuse it by tree alone.
  [ "${BASE_SENSITIVE}" != true ] || return 0
  runs="$(green_runs "${EQUIV_WORKFLOW}" \
    '.head_branch == "main" and (.event == "push" or .event == "schedule")')" || return 0
  while read -r id sha; do
    [ -n "${id}" ] || continue
    n=$((n + 1)); [ "${n}" -le "${MAX_RUNS}" ] || break
    [ "$(git rev-parse "${sha}^{tree}" 2>/dev/null)" = "${tree}" ] || continue
    if work_job_green "${id}"; then equiv_id="${id}"; return; fi
  done <<< "${runs}"
}

find_stack_match
find_equivalent
skip=false
{ [ "${match}" = intermediate ] || [ -n "${equiv_id}" ]; } && [ -n "${EQUIV_WORKFLOW}" ] && skip=true
[ -n "${match}" ] && echo "verified-tree: tree ${tree} matches green stack run ${run_id} as ${match}"
[ "${skip}" = true ] && echo "verified-tree: ${EQUIV_WORKFLOW} skipped (match=${match:-none} equiv=${equiv_id:-none})"
emit "${run_id}" "${match}" "${skip}" "${equiv_id}"
