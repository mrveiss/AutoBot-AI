#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Publish the `release-eligible` commit status on a pushed main SHA (#22979). Release promotion refuses a SHA whose
# status is not success (pipeline-scripts/release_eligibility.py).
#   gates not green                -> failure  (never releasable, whatever carried)
#   carried, match=tip             -> success  "tree verified by stack run N"
#   carried, match=intermediate    -> failure  "intermediate of stack run N: tree not tested on its own"
#   carried, match missing/unknown -> failure  (fail closed)
#   not carried (a full main run)  -> success  "full run"
# Inputs (env): REPO, SHA, GATES_OK, CARRIED_RUN, CARRIED_MATCH, RUN_URL. `gh` reads GH_TOKEN.
set -uo pipefail
source "$GITHUB_WORKSPACE/scripts/lib/retry.sh"   # retry_gh (#22828); the job checks out scripts/lib
: "${REPO:?}" "${SHA:?}"

if [ "${GATES_OK:-}" != "true" ]; then
  state=failure; desc="gates not green: not releasable"
elif [ -z "${CARRIED_RUN:-}" ]; then
  state=success; desc="full run"
elif [ "${CARRIED_MATCH:-}" = "tip" ]; then
  state=success; desc="tree verified by stack run ${CARRIED_RUN}"
elif [ "${CARRIED_MATCH:-}" = "intermediate" ]; then
  state=failure; desc="intermediate of stack run ${CARRIED_RUN}: tree not tested on its own"
else
  state=failure; desc="carried from stack run ${CARRIED_RUN} with an unknown match: not releasable"
fi
echo "release-eligible: ${state}: ${desc}"
retry_gh api "repos/${REPO}/statuses/${SHA}" -f state="${state}" -f context=release-eligible \
  -f description="${desc}" -f target_url="${RUN_URL:-}" > /dev/null
