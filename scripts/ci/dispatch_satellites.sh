#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Dispatch the advisory workflows (satellites) whose paths changed, for one pull request head (#22542, #20825).
#
# Called by ci.yml's `fan-out` job. One `gh workflow run` per satellite is one REST call against the token's
# hourly budget, so a satellite that already has a live or green dispatched run for this exact head is not
# dispatched again: one listing call replaces up to 25 redundant dispatches on a re-run. The run-name of every
# satellite is `PR #<n> @ <head sha>`, which is what the listing matches on.
#
# A dispatch answered with a server error (`HTTP 5xx`, e.g. "could not create workflow dispatch event: HTTP 500")
# is retried up to DISPATCH_MAX_ATTEMPTS times, waiting DISPATCH_RETRY_BACKOFF_SECONDS * attempt between tries; a
# 4xx or any other failure fails at once (#22803). `gh` exits 1 for every error, so the class is read off its message.
#
# Env: GH_TOKEN, GITHUB_REPOSITORY, GITHUB_REF_NAME, SATELLITES (json array), PR_NUMBER, HEAD_SHA, BASE_SHA,
#      BASE_REF, HEAD_REF. GITHUB_STEP_SUMMARY is optional.
set -euo pipefail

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

# Prints why a satellite does not apply to this base/head, or nothing when it does.
skip_reason() {
  local key="$1"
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
  local q="event=workflow_dispatch&branch=${GITHUB_REF_NAME}&per_page=100&page=$1"
  gh api "repos/${GITHUB_REPOSITORY}/actions/runs?${q}" \
    --jq ".workflow_runs as \$runs | (\$runs[] | select(.display_title == \"PR #${PR_NUMBER} @ ${HEAD_SHA}\")
      | select(.conclusion == null or .conclusion == \"success\") | .path), (\$runs | length)"
}

# Workflow paths that already have a queued, running or green dispatched run for this head. Newest runs come first,
# so reading stops at the first short page or after LOOKUP_MAX_PAGES, whichever is sooner.
already_dispatched() {
  local page=1 out count
  while [ "${page}" -le "${LOOKUP_MAX_PAGES}" ]; do
    out=$(dispatched_page "${page}" 2>/dev/null) || break
    count=$(tail -n 1 <<<"${out}")
    sed '$d' <<<"${out}"
    [ "${count}" -ge 100 ] || break
    page=$((page + 1))
  done
}

# Attempts per dispatch and the base wait between them (a 5xx on the dispatch call is transient, #22803).
DISPATCH_MAX_ATTEMPTS="${DISPATCH_MAX_ATTEMPTS:-3}"
DISPATCH_RETRY_BACKOFF_SECONDS="${DISPATCH_RETRY_BACKOFF_SECONDS:-5}"

# One dispatch of satellite $1; retries only an answer that names `HTTP 5xx`, every other failure returns at once.
dispatch_one() {
  local key="$1" attempt=1 out
  while true; do
    if out=$(gh workflow run "${key}.yml" --repo "${GITHUB_REPOSITORY}" --ref "${GITHUB_REF_NAME}" \
      -f pr_number="${PR_NUMBER}" -f head_sha="${HEAD_SHA}" -f base_sha="${BASE_SHA}" 2>&1); then
      [ -z "${out}" ] || echo "${out}"
      return 0
    fi
    echo "${out}" >&2
    if [ "${attempt}" -ge "${DISPATCH_MAX_ATTEMPTS}" ] || ! grep -Eq 'HTTP 5[0-9]{2}' <<<"${out}"; then
      return 1
    fi
    echo "dispatch ${key}.yml: server error, retry $((attempt + 1)) of ${DISPATCH_MAX_ATTEMPTS}" >&2
    sleep "$((attempt * DISPATCH_RETRY_BACKOFF_SECONDS))"
    attempt=$((attempt + 1))
  done
}

main() {
  local failed=0 failed_keys="" key reason existing
  existing=$(already_dispatched)
  for key in $(jq -r '.[]' <<<"${SATELLITES}"); do
    reason=$(skip_reason "${key}")
    if [ -n "${reason}" ]; then echo "skip ${key}: ${reason}"; continue; fi
    if grep -qx ".github/workflows/${key}.yml" <<<"${existing}"; then
      echo "skip ${key}: already dispatched for #${PR_NUMBER} at ${HEAD_SHA}"
      continue
    fi
    echo "dispatch ${key}.yml for #${PR_NUMBER} at ${HEAD_SHA}"
    if ! dispatch_one "${key}"; then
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
