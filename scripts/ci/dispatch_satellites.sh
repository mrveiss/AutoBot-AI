#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Dispatch the advisory workflows (satellites) whose paths changed, for one pull request head or one landing stack
# (#22542, #20825). A satellite has no `push` trigger (owner rule 2026-12-09: CI runs only on the landing stack), so a
# stack run is the one place a check that used to run after a merge to main runs before it. A stack has no pull request:
# PR_NUMBER is empty, IS_STACK=true, the dispatch ref is the `stack/*` branch and its runs are matched by head SHA.
#
# Called by ci.yml's `fan-out` job. One `gh workflow run` per satellite is one REST call against the token's
# hourly budget, so a satellite that already has a live or green dispatched run for this exact head is not
# dispatched again: one listing call replaces up to 25 redundant dispatches on a re-run. The run-name of every
# satellite is `PR #<n> @ <head sha>`, which is what the listing matches on.
#
# A dispatch answered with a transient error (GH_TRANSIENT_ERE, e.g. "could not create workflow dispatch event: HTTP 500")
# is retried up to DISPATCH_MAX_ATTEMPTS times, waiting DISPATCH_RETRY_BACKOFF_SECONDS * attempt between tries
# (the shared scripts/lib/retry.sh); a 4xx or any other failure fails at once (#22803). `gh` exits 1 for every
# error, so the class is read off its message. A dispatch is not idempotent (a timeout can follow an accepted
# dispatch), so before each repeat the run listing is read again and a satellite that now has a run is not resent.
#
# GitHub dispatches a workflow only from the default branch, so a satellite this pull request adds answers
# "HTTP 404: workflow ... not found on the default branch" until it is merged (#22885). Each satellite that would be
# dispatched is therefore looked up first (one more REST call per satellite per run): a 404 skips it with a notice
# and does not fail the fan-out (it first runs on the first stack after the merge) ONLY when the satellite's file
# .github/workflows/<key>.yml is absent at BASE_SHA (checked through the contents API, only in the 404 case, #22888);
# a 404 for a file that exists at the base (renamed or deleted on the default branch) fails closed, as does a lookup or
# base check that fails any other way (after the retry above): counted like a failed dispatch.
#
# Env: GH_TOKEN, GITHUB_REPOSITORY, GITHUB_REF_NAME, SATELLITES (json array), PR_NUMBER (empty on a stack), HEAD_SHA,
#      BASE_SHA, BASE_REF, HEAD_REF, IS_STACK (optional, 'true' on a stack run). GITHUB_STEP_SUMMARY is optional.
set -euo pipefail

# shellcheck source=scripts/lib/retry.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/retry.sh"

# The branch conditions the satellites' old `pull_request` blocks carried (`branches:`), kept here in one place.
main_only=" co-located-smoke hardened-smoke-test import-hermeticity-sweep train-content-gate "
main_or_release=" company-os-contract company-os-workflow-e2e slm-migration-gate
 ssot-coverage test-durations trajectory-eval "
release_only=" phase_validation "

# True when word $1 is in the whitespace-separated list $2 (the lists above wrap across lines).
in_list() {
  local word
  for word in $2; do [ "${word}" = "$1" ] && return 0; done
  return 1
}

# Prints why a satellite does not apply to this base/head, or nothing when it does. A stack is cut from main and
# lands on it: it takes every main-only and main-or-release satellite, and also the release-only one, which has no
# other run on main now that a push to main starts none.
skip_reason() {
  local key="$1"
  if [ "${IS_STACK:-}" = "true" ]; then
    [ "${key}" = "train-content-gate" ] && echo "not a train head"
    return 0
  fi
  if in_list "${key}" "${main_only}" && [ "${BASE_REF}" != "main" ]; then echo "base is ${BASE_REF}"; return; fi
  if in_list "${key}" "${main_or_release}" && [ "${BASE_REF}" != "main" ] && [ "${BASE_REF}" != "release" ]; then
    echo "base is ${BASE_REF}"; return
  fi
  if in_list "${key}" "${release_only}" && [ "${BASE_REF}" != "release" ]; then echo "base is ${BASE_REF}"; return; fi
  if [ "${key}" = "train-content-gate" ]; then
    case "${HEAD_REF}" in train-*) ;; *) echo "not a train head" ;; esac
  fi
}

# Pages of dispatched runs read before concluding that none matches; a page holds 100 runs.
LOOKUP_MAX_PAGES="${DISPATCH_LOOKUP_MAX_PAGES:-5}"

# One page of dispatched runs on the dispatch ref, narrowed server-side; prints the matching workflow paths, then
# the page's run count on the last line.
dispatched_page() {
  local q="event=workflow_dispatch&branch=${GITHUB_REF_NAME}&per_page=100&page=$1" pick
  # A pull request's runs are named `PR #<n> @ <head sha>`; a stack run has no number, so its runs are the ones on the
  # stack branch at the stack tip.
  if [ -n "${PR_NUMBER}" ]; then
    pick=".display_title == \"PR #${PR_NUMBER} @ ${HEAD_SHA}\""
  else
    pick=".head_sha == \"${HEAD_SHA}\""
  fi
  retry_gh api "repos/${GITHUB_REPOSITORY}/actions/runs?${q}" \
    --jq ".workflow_runs as \$runs | (\$runs[] | select(${pick})
      | select(.conclusion == null or .conclusion == \"success\") | .path), (\$runs | length)"
}

# Workflow paths that already have a queued, running or green dispatched run for this head. Newest runs come first,
# so reading stops at the first short page or after LOOKUP_MAX_PAGES, whichever is sooner. Exit status 1 when a page
# could not be read: what was printed is then incomplete, so "not listed" does not mean "not dispatched".
already_dispatched() {
  local page=1 out count
  while [ "${page}" -le "${LOOKUP_MAX_PAGES}" ]; do
    out=$(dispatched_page "${page}" 2>/dev/null) || return 1
    count=$(tail -n 1 <<<"${out}")
    sed '$d' <<<"${out}"
    [ "${count}" -ge 100 ] || break
    page=$((page + 1))
  done
}

# Attempts per dispatch and the base wait between them (a 5xx on the dispatch call is transient, #22803).
DISPATCH_MAX_ATTEMPTS="${DISPATCH_MAX_ATTEMPTS:-3}"
DISPATCH_RETRY_BACKOFF_SECONDS="${DISPATCH_RETRY_BACKOFF_SECONDS:-5}"

# RETRY_LANDED_FN of dispatch_one: 0 when the satellite being dispatched (DISPATCH_KEY) already has a run for this
# head, 1 when the lookup read every page and found none, 2 when a page failed and no run was seen (a run seen on
# an earlier page still counts as landed: the failure cannot undo it). A dispatch is NOT
# idempotent: a timeout can arrive after GitHub accepted it, and a repeat would dispatch the satellite twice, so
# retry_transient repeats it only on a 1 and stops on a 2.
dispatch_landed() {
  local existing rc=0
  existing=$(already_dispatched) || rc=$?
  if grep -qx ".github/workflows/${DISPATCH_KEY}.yml" <<<"${existing}"; then return 0; fi
  [ "${rc}" -eq 0 ] || return 2
  return 1
}

# One dispatch of satellite $1; retries only a transient answer (GH_TRANSIENT_ERE, #22828), every other failure
# returns at once, and before each repeat the run lookup is read again (dispatch_landed): a dispatch that took
# effect is not sent twice.
dispatch_one() {
  DISPATCH_KEY="$1"
  RETRY_LANDED_FN=dispatch_landed retry_transient "${DISPATCH_MAX_ATTEMPTS}" "${DISPATCH_RETRY_BACKOFF_SECONDS}" "${GH_TRANSIENT_ERE}" \
    gh workflow run "$1.yml" --repo "${GITHUB_REPOSITORY}" --ref "${GITHUB_REF_NAME}" \
    -f pr_number="${PR_NUMBER}" -f head_sha="${HEAD_SHA}" -f base_sha="${BASE_SHA}"
}

# Looks up satellite $1's workflow on the default branch (#22885). Exit 0 when it is there, 1 when GitHub answers
# HTTP 404 (not on the default branch yet), 2 for any other failure; LOOKUP_ERROR holds the lookup's message. `gh`
# exits 1 for every error, so the 404 is read off the message; retry_gh repeats a transient 5xx and returns a 404 at once.
workflow_on_default_branch() {
  local err_file rc=0
  err_file=$(mktemp)
  retry_gh api "repos/${GITHUB_REPOSITORY}/actions/workflows/$1.yml" --jq .id >/dev/null 2>"${err_file}" || rc=$?
  LOOKUP_ERROR=$(cat "${err_file}")
  rm -f "${err_file}"
  [ "${rc}" -eq 0 ] && return 0
  if grep -q 'HTTP 404' <<<"${LOOKUP_ERROR}"; then return 1; fi
  return 2
}

# Is satellite $1's workflow file in the base commit (#22888)? Exit 0 when present, 1 when absent (HTTP 404), 2 when it
# could not be determined (LOOKUP_ERROR holds the message). Asked of the GitHub API, not local git: the fan-out job
# checks out sparsely at depth 1 (ci.yml), so BASE_SHA is not a local object and `git cat-file` could not tell "absent"
# from "not fetched".
workflow_at_base() {
  local err_file rc=0
  err_file=$(mktemp)
  retry_gh api "repos/${GITHUB_REPOSITORY}/contents/.github/workflows/$1.yml?ref=${BASE_SHA}" --jq .path >/dev/null 2>"${err_file}" || rc=$?
  LOOKUP_ERROR=$(cat "${err_file}")
  rm -f "${err_file}"
  [ "${rc}" -eq 0 ] && return 0
  if grep -q 'HTTP 404' <<<"${LOOKUP_ERROR}"; then return 1; fi
  return 2
}

# Dispatches satellite $1 when its workflow is on the default branch. A workflow this pull request adds is not (404)
# and is absent at BASE_SHA: it is skipped, not failed, and first runs on the first stack after the merge (#22885). A 404
# for a file that exists at the base is a satellite main should have (renamed/deleted there): fails closed (#22888),
# as does a lookup, or a base check, that fails otherwise: returns 1 like a failed dispatch. On a pull request into
# `release` BASE_SHA is on release while the dispatch runs the default branch's file, so a satellite present on release
# but not on the default branch fails closed too: there is no file for the dispatch to run.
dispatch_or_skip() {
  local key="$1" rc=0 base_rc=0
  workflow_on_default_branch "${key}" || rc=$?
  if [ "${rc}" -eq 1 ]; then
    workflow_at_base "${key}" || base_rc=$?
    if [ "${base_rc}" -eq 0 ]; then
      echo "workflow ${key}.yml exists at the base ${BASE_SHA} but GitHub does not have it registered on the default branch (not dispatched, #22888)" >&2
      return 1
    fi
    if [ "${base_rc}" -ne 1 ]; then
      echo "base check failed for ${key}.yml (not dispatched, #22888): ${LOOKUP_ERROR}" >&2
      return 1
    fi
    echo "skip ${key}: new in this pull request — GitHub dispatches a workflow only once it is on the default branch; it first runs on the first stack after the merge (#22885)"
    echo "::notice title=satellite-not-dispatchable::${key}.yml is new in #${PR_NUMBER:-this stack}; it first runs on the first stack after the merge"
    # Where the coordinator reads; only a file absent at BASE_SHA gets here (#22888).
    echo "satellite-not-on-default-branch pr=#${PR_NUMBER} head=${HEAD_SHA} workflow=${key}" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
    return 0
  fi
  if [ "${rc}" -ne 0 ]; then
    echo "workflow lookup failed for ${key}.yml (not dispatched): ${LOOKUP_ERROR}" >&2
    return 1
  fi
  echo "dispatch ${key}.yml for #${PR_NUMBER} at ${HEAD_SHA}"
  dispatch_one "${key}"
}

main() {
  local failed=0 failed_keys="" key reason existing
  existing=$(already_dispatched) || echo "run lookup failed: dispatching every applicable satellite" >&2
  for key in $(jq -r '.[]' <<<"${SATELLITES}"); do
    reason=$(skip_reason "${key}")
    if [ -n "${reason}" ]; then echo "skip ${key}: ${reason}"; continue; fi
    if grep -qx ".github/workflows/${key}.yml" <<<"${existing}"; then
      echo "skip ${key}: already dispatched for #${PR_NUMBER} at ${HEAD_SHA}"
      continue
    fi
    if ! dispatch_or_skip "${key}"; then
      failed=1
      failed_keys="${failed_keys} ${key}"
    fi
  done
  # A failed dispatch reaches no gate (the satellites are advisory), so it is written where the coordinator
  # reads it: one `satellite-dispatch-failed` line per run, with the pull request, head and workflows.
  if [ "${failed}" -ne 0 ]; then
    echo "satellite-dispatch-failed pr=#${PR_NUMBER} head=${HEAD_SHA} workflows=${failed_keys# }" |
      tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
    echo "::error title=satellite-dispatch-failed::#${PR_NUMBER} at ${HEAD_SHA}:${failed_keys}"
  fi
  return "${failed}"
}

main "$@"
