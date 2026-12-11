#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Publish the `release-eligible` commit status on a pushed main SHA (#22979). Release promotion refuses a SHA whose
# status is not success (pipeline-scripts/release_eligibility.py). No CI runs on a push to main (owner rule
# 2026-12-09), so a SHA is releasable only when a green stack run verified exactly its tree:
#   no stack run verified the tree -> failure  (fail closed: nothing tested it)
#   match=tip                      -> success  "tree verified by stack run N"
#   match=intermediate             -> failure  "intermediate of stack run N: tree not tested on its own"
#   a run with an unknown match    -> failure  (fail closed)
# Inputs (env): REPO, SHA, CARRIED_RUN, CARRIED_MATCH, RUN_URL. `gh` reads GH_TOKEN.
set -uo pipefail
source "$GITHUB_WORKSPACE/scripts/lib/retry.sh"   # retry_gh (#22828); the job checks out scripts/lib
: "${REPO:?}" "${SHA:?}"

if [ -z "${CARRIED_RUN:-}" ]; then
  state=failure; desc="no green stack run verified this tree: not releasable"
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
