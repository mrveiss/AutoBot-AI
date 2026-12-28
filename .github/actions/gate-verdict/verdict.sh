#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Verdict of one required-context gate (#18208). Read from the environment so the
# composite action and the test drive the same code. The ORDER is the contract:
#
#   0. pull request not admitted (no land-next slot or main->release promotion, #20825) -> FAIL, checked before detection: the work never ran
#   1. detection did not succeed        -> FAIL  (cannot tell whether the gate applies)
#   2. draft pull request               -> FAIL  "draft: mark ready for review" (D4)
#   2b. held pull request (dependabot, or the release promotion, #21519) -> FAIL  "held": the work was not run,
#       so nothing is verified (#21490)
#   3. the gate does not apply          -> PASS  "not affected"
#   4. the work finished and passed     -> PASS
#   5. anything else                    -> FAIL  (failed, cancelled, skipped, timed out); the message names the
#      ROOT failing job(s) only, never one cancelled or skipped because of another (#22910)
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

echo "context=${GATE_CONTEXT} changes=${GATE_CHANGES_RESULT} applies=${GATE_APPLIES}" \
  "work_ok=${GATE_WORK_OK} event=${GATE_EVENT} draft=${GATE_DRAFT}"

if [ "${GATE_ADMITTED}" != "true" ] && [ "${GATE_EVENT}" = "pull_request" ]; then
  echo "::error title=${GATE_CONTEXT}::not admitted to a CI slot: not land-next, not a main->release promotion"
  echo "Only admitted pull requests (land-next slot, or a main->release promotion) run any job (#20825), so"
  echo "nothing behind '${GATE_CONTEXT}' was verified. It is neither passed nor skipped."
  exit 1
fi

if [ "${GATE_CHANGES_RESULT}" != "success" ]; then
  echo "::error title=${GATE_CONTEXT}::path detection ${GATE_CHANGES_RESULT}" \
    "-- cannot tell whether this gate applies, so it cannot pass"
  exit 1
fi

# #23643: the nightly full suite on main runs the python suite only; the other gates have no work to judge. Their
# check runs are `<caller job> / <name>`, never a required context.
if [ "${AUTOBOT_NIGHTLY:-false}" = "true" ] && [ "${GATE_CONTEXT}" != "python-suite" ]; then
  echo "not part of the nightly full suite: nothing to verify for '${GATE_CONTEXT}'"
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

if [ "${GATE_WORK_OK}" = "true" ]; then
  echo "'${GATE_CONTEXT}' verified: ${GATE_WORK_DETAIL:-work passed}"
  exit 0
fi

# Name the ROOT failure (#22910, #23006): a job whose own steps failed (`name=failure`). A job that is `cancelled` or
# `skipped` is a consequence of another, so it is not named as a cause. Fail closed all the same: when no job reports
# `failure` (everything cancelled or skipped, or no result recorded) the whole detail is printed instead.
roots=""
for token in ${GATE_WORK_DETAIL}; do
  case "${token}" in
    *=failure) roots="${roots:+${roots} }${token}" ;;
  esac
done
if [ -n "${roots}" ]; then
  echo "::error title=${GATE_CONTEXT}::upstream failed: ${roots}"
else
  echo "::error title=${GATE_CONTEXT}::upstream failed: no job reported a failure (${GATE_WORK_DETAIL:-no result recorded})"
fi
exit 1
