#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Verdict of one required-context gate (#18208). Read from the environment so the
# composite action and the test drive the same code. The ORDER is the contract:
#
#   0. pull request not admitted (no land-next slot, main->release promotion or preflight dispatch, #20825, #22910)
#      -> FAIL, checked before detection: the work never ran
#   1. detection did not succeed        -> FAIL  (cannot tell whether the gate applies)
#   1b. a push to main whose tree a green stack run verified (#22979) -> PASS "carried from run N": GATE_CARRIED_RUN
#       is set only by the `verified-tree` lookup, which fails closed (empty = every gate runs); push events only
#   2. draft pull request               -> FAIL  "draft: mark ready for review" (D4)
#   2b. held pull request (dependabot, or the release promotion, #21519) -> FAIL  "held": the work was not run,
#       so nothing is verified (#21490)
#   3. the gate does not apply          -> PASS  "not affected"
#   3b. a `tier: preflight` run (#22910) and the gate applies -> FAIL  "preflight: not verified, not mergeable":
#       the work was not run (mirrors 2b `held`, #21490), so it is neither passed nor skipped. Step 3 stays
#       before it, so a gate that does not apply still passes. Only a gate whose caller passes
#       GATE_PREFLIGHT=true gets this; code-quality, verify-generated-types and verify-precommit-config never do
#       (their work runs on pre-flight), so they keep their real verdict.
#   4. the work finished and passed     -> PASS
#   5. anything else                    -> FAIL  (failed, cancelled, skipped, timed out)
#
# An unrelated-label event never reaches this script: ci.yml skips the gate job on it (the earlier
# verdict stands), so there is no "no-op success" path and an un-admitted pull request never exits 0.
#
# A cancelled upstream normally never reaches (5): each gate runs
# .github/actions/cancel-run-on-cancelled-upstream first, which ends the run
# `cancelled` (#17764). (5) still fails it, as the backstop if that step is skipped.
#
# A gate that applies but whose work is `skipped` fails (5): a skipped suite is no
# evidence a suite ran (#18106). Only (3) may pass without work, and it names the
# reason so a reader of the log can tell "nothing to verify" from "verified".
set -euo pipefail

: "${GATE_CONTEXT:?GATE_CONTEXT is required}"
: "${GATE_CHANGES_RESULT:?GATE_CHANGES_RESULT is required}"
: "${GATE_APPLIES:?GATE_APPLIES is required}"
: "${GATE_WORK_OK:?GATE_WORK_OK is required}"
: "${GATE_EVENT:?GATE_EVENT is required}"
GATE_DRAFT="${GATE_DRAFT:-false}"
GATE_DRAFT_GATED="${GATE_DRAFT_GATED:-true}"
GATE_HELD="${GATE_HELD:-false}"
GATE_ADMITTED="${GATE_ADMITTED:-false}"   # unset is not admitted: fail closed (#20825)
GATE_WORK_DETAIL="${GATE_WORK_DETAIL:-}"
GATE_PREFLIGHT="${GATE_PREFLIGHT:-false}"  # unset is the full tier: nothing is excused
GATE_CARRIED_RUN="${GATE_CARRIED_RUN:-}"   # unset is nothing carried: the gate judges its own work (#22979)

echo "context=${GATE_CONTEXT} changes=${GATE_CHANGES_RESULT} applies=${GATE_APPLIES}" \
  "work_ok=${GATE_WORK_OK} event=${GATE_EVENT} draft=${GATE_DRAFT}"

if [ "${GATE_ADMITTED}" != "true" ] && [ "${GATE_EVENT}" = "pull_request" ]; then
  echo "::error title=${GATE_CONTEXT}::not admitted to a CI slot: not land-next, not a main->release promotion, not a preflight dispatch"
  echo "Only admitted pull requests (a land-next slot, a main->release promotion, or a workflow_dispatch with tier=preflight) run any job (#20825), so"
  echo "nothing behind '${GATE_CONTEXT}' was verified. It is neither passed nor skipped."
  exit 1
fi

if [ "${GATE_CHANGES_RESULT}" != "success" ]; then
  echo "::error title=${GATE_CONTEXT}::path detection ${GATE_CHANGES_RESULT}" \
    "-- cannot tell whether this gate applies, so it cannot pass"
  exit 1
fi

if [ -n "${GATE_CARRIED_RUN}" ] && [ "${GATE_EVENT}" = "push" ]; then
  case "${GATE_CARRIED_RUN}" in
    *[!0-9]*) echo "::error title=${GATE_CONTEXT}::carried run id '${GATE_CARRIED_RUN}' is not a run id"; exit 1 ;;
  esac
  echo "'${GATE_CONTEXT}' verified: carried from green stack run ${GATE_CARRIED_RUN}, which tested this exact tree"
  exit 0
fi

if [ "${GATE_DRAFT_GATED}" = "true" ] && [ "${GATE_EVENT}" = "pull_request" ] && [ "${GATE_DRAFT}" = "true" ]; then
  echo "::error title=${GATE_CONTEXT}::draft: mark ready for review"
  echo "This pull request is a draft, so the work behind '${GATE_CONTEXT}' was not run."
  echo "Marking it ready for review starts a new run. Re-running THIS run replays the draft"
  echo "payload and fails here again (#18106): start the run for the current state instead."
  exit 1
fi

if [ "${GATE_HELD}" = "true" ] && [ "${GATE_EVENT}" = "pull_request" ]; then
  echo "::error title=${GATE_CONTEXT}::held: dependabot or release promotion pull request," \
    "the work behind this context was not run"
  echo "A dependabot or release promotion pull request does not start the full suite on its own" \
    "(#21490, #21519), so nothing behind"
  echo "'${GATE_CONTEXT}' was verified. It is neither passed nor skipped. It runs on a merge-train branch,"
  echo "or when the pull request carries the 'ci:full' label and a new run starts."
  exit 1
fi

if [ "${GATE_APPLIES}" != "true" ]; then
  echo "not affected: no path behind '${GATE_CONTEXT}' changed, so there is nothing to verify"
  exit 0
fi

if [ "${GATE_PREFLIGHT}" = "true" ]; then
  echo "::error title=${GATE_CONTEXT}::preflight: not verified, not mergeable"
  echo "This is a tier=preflight run (#22910): the work behind '${GATE_CONTEXT}' was not run, so nothing is"
  echo "verified. It is neither passed nor skipped, and it never makes the pull request mergeable."
  exit 1
fi

if [ "${GATE_WORK_OK}" = "true" ]; then
  echo "'${GATE_CONTEXT}' verified: ${GATE_WORK_DETAIL:-work passed}"
  exit 0
fi

echo "::error title=${GATE_CONTEXT}::the work behind this context did not pass" \
  "(${GATE_WORK_DETAIL:-no result recorded})"
exit 1
