#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Live pull-request facts for a coordinator-dispatched run (#20825). Contract: action.yml next to this file;
# repo_tests/pr_context_test.py drives this script against a fake `gh`.
#
# Inputs (env): PR_NUMBER, HEAD_SHA, BASE_SHA (the dispatch pins), REPO, RUN_ID, RUN_SHA (github.sha), RUN_REF (github.ref),
# RUNNER_TEMP, GITHUB_OUTPUT, CANCEL_WAIT_SECONDS (default 120), EVENT_NAME (github.event_name, #22843),
# TIER (inputs.tier; empty = full, #22910). `gh` reads GH_TOKEN.
set -euo pipefail

# shellcheck source=scripts/lib/retry.sh
source "$(dirname "${BASH_SOURCE[0]}")/../../../scripts/lib/retry.sh"   # retry_gh: one GitHub 502 must not fail the run (#22828)

emit() { printf '%s=%s\n' "$1" "$2" >> "${GITHUB_OUTPUT}"; }
fail() { echo "::error::pr-context: $*" >&2; exit 1; }
# The base pin is the merge base: an ancestor of the head AND of the base branch. An older base only widens
# the diff; a base that hides changes is refused.
status() { retry_gh api "repos/${REPO}/compare/$1...$2" --jq '.status' 2>/dev/null || echo unreadable; }
PR_FACTS="number head-sha base-sha base-ref head-ref head-repo same-repo author author-type draft labels admitted commits title body-file pull-file"

# A stack run (#22843): the PR coordinator merges up to four individually-green pull requests onto `stack/<ts>`
# and dispatches ci.yml once on the tip. The tip is no pull request's head, so there is no live head to compare
# and no pull request to read: the pins are validated against the repository instead. is-pr stays false (the
# run behaves like a push to main, full gates for the changed paths) and is-stack is true so that the paths
# which are gated on "a change under review" can include it. Every check fails; none cancels. A pull request
# dispatch cancels a stale head because a NEWER run for the same pull request supersedes it; a stack ref has
# no such successor (its concurrency group is the ref and never cancels), so a pin that does not match the run
# is an operator or race error that must be seen, and a red on a stack tip lands nothing.
stack_run() {
  [[ "${HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || fail "head_sha is not a full commit SHA"
  [[ "${BASE_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || fail "base_sha is not a full commit SHA"
  [ "${BASE_SHA}" != "${HEAD_SHA}" ] || fail "base_sha equals head_sha: the diff would be empty and every gate would pass 'not affected'"
  [ "${RUN_SHA}" = "${HEAD_SHA}" ] || fail "stack run commit ${RUN_SHA} is not the pinned head_sha ${HEAD_SHA}: the stack branch moved after the dispatch"
  local default_branch
  default_branch="$(retry_gh api "repos/${REPO}" --jq '.default_branch' 2>/dev/null || echo "")"
  [ -n "${default_branch}" ] || fail "cannot read the default branch of ${REPO}"
  case "$(status "${BASE_SHA}" "${HEAD_SHA}")" in ahead) ;; *) fail "base_sha is not an ancestor of the stack head" ;; esac
  case "$(status "${BASE_SHA}" "${default_branch}")" in ahead|identical) ;; *) fail "base_sha is not on ${default_branch}" ;; esac
  for k in ${PR_FACTS}; do case "$k" in head-sha|base-sha) ;; *) emit "$k" "" ;; esac; done   # the pins are emitted once, below
  emit head-sha "${HEAD_SHA}"
  emit base-sha "${BASE_SHA}"
  emit is-pr false
  emit is-stack true
}

# Not a pull-request run: every output is empty. push, schedule and merge_group have no pins at all, and a manual
# workflow_dispatch of a satellite (pr_number, head_sha and base_sha all optional there) sends none either, so it
# keeps the empty outputs. Pins WITHOUT a pull request number are the case that needs a verdict (#22843): they are
# a stack run on a `stack/*` ref and FAIL CLOSED on any other ref, because is-pr=false is trusted and would pair
# with a base nobody validated as a pull request's, letting every gate report "not affected". ci.yml requires
# head_sha and base_sha, so a ci.yml dispatch always lands in stack-or-refuse.
if [ -z "${PR_NUMBER:-}" ]; then
  if [ "${EVENT_NAME:-}" = "workflow_dispatch" ] && { [ -n "${HEAD_SHA:-}" ] || [ -n "${BASE_SHA:-}" ]; }; then
    case "${RUN_REF:-}" in
      refs/heads/stack/?*) stack_run; exit 0 ;;
      *) fail "pins without a pull request are only valid on a stack/* ref (got '${RUN_REF:-}')" ;;
    esac
  fi
  for k in ${PR_FACTS}; do emit "$k" ""; done
  emit is-pr false
  emit is-stack false
  exit 0
fi

[[ "${PR_NUMBER}" =~ ^[0-9]+$ ]] || fail "pr_number '${PR_NUMBER}' is not a number"
[[ "${HEAD_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || fail "head_sha is not a full commit SHA"
[[ "${BASE_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || fail "base_sha is not a full commit SHA"
[ "${BASE_SHA}" != "${HEAD_SHA}" ] || fail "base_sha equals head_sha: the diff would be empty and every gate would pass 'not affected'"

pr="$(retry_gh api "repos/${REPO}/pulls/${PR_NUMBER}")" || fail "cannot read pull request #${PR_NUMBER}"
live_head="$(jq -r '.head.sha' <<<"${pr}")"

# A stale dispatch ENDS CANCELLED, never failed: a failure would publish red required contexts on a commit
# that a newer run is about to judge. The run is force-cancelled; if that does not stop this step, fail closed.
if [ "${RUN_SHA}" != "${HEAD_SHA}" ] || [ "${live_head}" != "${HEAD_SHA}" ]; then
  echo "::notice::stale dispatch: pinned ${HEAD_SHA}, run ${RUN_SHA}, pull request head ${live_head}; cancelling this run"
  retry_gh api -X POST "repos/${REPO}/actions/runs/${RUN_ID}/force-cancel" >/dev/null || fail "could not cancel the stale run"
  sleep "${CANCEL_WAIT_SECONDS:-120}"
  fail "the cancel of a stale dispatch did not take effect"
fi

# A fork head runs only from the coordinator's mirror: the run's ref is exactly `ci/pr-<N>`, and the check above
# already proved the run's commit is the pull request's live head. Anything else is a fork head that was
# dispatched from a branch the coordinator did not mirror, so no secret or self-hosted job may see it.
if [ "$(jq -r --arg r "${REPO}" '(.head.repo.full_name // "") == $r' <<<"${pr}")" != "true" ] \
   && [ "${RUN_REF:-}" != "refs/heads/ci/pr-${PR_NUMBER}" ]; then
  fail "the head of pull request #${PR_NUMBER} is not in ${REPO} and the run's ref '${RUN_REF:-}' is not refs/heads/ci/pr-${PR_NUMBER}: a fork head runs only from the coordinator's mirror"
fi

[ "$(jq -r '.state' <<<"${pr}")" = "open" ] || fail "pull request #${PR_NUMBER} is not open"
base_ref="$(jq -r '.base.ref' <<<"${pr}")"

case "$(status "${BASE_SHA}" "${HEAD_SHA}")" in ahead) ;; *) fail "base_sha is not an ancestor of the head" ;; esac
case "$(status "${BASE_SHA}" "${base_ref}")" in ahead|identical) ;; *) fail "base_sha is not on the base branch ${base_ref}" ;; esac

printf '%s\n' "${pr}" > "${RUNNER_TEMP}/pr.json"   # the whole pull request, for scripts that read the payload
jq -r '.body // ""' <<<"${pr}" > "${RUNNER_TEMP}/pr-body.md"   # never an output or an expression: it is untrusted text
emit is-pr true
emit is-stack false
emit number "${PR_NUMBER}"
emit head-sha "${HEAD_SHA}"
emit base-sha "${BASE_SHA}"
emit base-ref "${base_ref}"
emit head-ref "$(jq -r '.head.ref' <<<"${pr}")"
emit head-repo "$(jq -r '.head.repo.full_name // ""' <<<"${pr}")"
emit same-repo "$(jq -r --arg r "${REPO}" '(.head.repo.full_name // "") == $r' <<<"${pr}")"
emit author "$(jq -r '.user.login' <<<"${pr}")"
emit author-type "$(jq -r '.user.type' <<<"${pr}")"
emit draft "$(jq -r '.draft == true' <<<"${pr}")"
emit labels "$(jq -c '[.labels[].name]' <<<"${pr}")"
# Admitted = holds a CI slot (land-next) OR is a main->release promotion (head is this repo's default branch) OR is a
# `preflight` dispatch (#22910, owner 2026-12-09): a preflight verifies nothing and publishes no required context, so
# it needs no slot. A promotion runs no CI and takes no slot, so its metadata checks must not fail closed on a label
# it can never carry (#21519). A hotfix branch into release still needs a slot, and a full-tier run still needs
# land-next. The fork boundary above is unchanged: a fork head still runs only from the coordinator's mirror.
# Admission only lets the cheap metadata gates pass; ci.yml still holds the release promotion's expensive work.
admitted="$(jq -r '[.labels[].name] | index("land-next") != null' <<<"${pr}")"
if [ "${admitted}" != "true" ] && [ "${base_ref}" = "release" ]; then
  default_branch="$(retry_gh api "repos/${REPO}" --jq '.default_branch' 2>/dev/null || echo "")"
  admitted="$(jq -r --arg r "${REPO}" --arg d "${default_branch}" \
    '$d != "" and .head.ref == $d and (.head.repo.full_name // "") == $r' <<<"${pr}")"
fi
if [ "${admitted}" != "true" ] && [ "${EVENT_NAME:-}" = "workflow_dispatch" ] && [ "${TIER:-}" = "preflight" ]; then
  admitted=true
fi
emit admitted "${admitted}"
emit commits "$(jq -r '.commits' <<<"${pr}")"
emit title "$(jq -r '.title' <<<"${pr}" | tr -d '\r\n')"
emit body-file "${RUNNER_TEMP}/pr-body.md"
emit pull-file "${RUNNER_TEMP}/pr.json"
