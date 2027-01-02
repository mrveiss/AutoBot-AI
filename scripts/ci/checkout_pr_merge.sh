#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Check out one pull request MERGED onto the current main, through GitHub's own merge ref (#23083, #18499): a defect
# that only shows against today's main (#22537) is invisible to a head-only check, and most ratchets count on the merged
# tree. Both jobs of pr-precheck.yml that run the pull request's code call this.
#
# The token reaches the fetches as a per-command header and is never persisted. GitHub recomputes the merge ref
# asynchronously, so a ref that is not exactly (current main, the pinned head) is retried, then refused, never tested.
#
# Output `state`: ok | conflict (mergeable is false for the pinned head, on main) | stale (a moved head, another base,
# or a merge ref not built from the pinned head on current main) | infra (no usable ref although mergeable was not
# false). New attempts stop after MERGE_LOOKUP_BUDGET_S; the step's own bound ends the attempt in flight.
#
# On `ok` the tree is the merge commit, and AUTOBOT_RATCHET_BASE_SHA is main as merged: a dispatched run has no other
# base a ratchet may read (repo_tests/_ratchet_base.py).
#
# Environment: GH_TOKEN, PR_NUMBER, HEAD_SHA, KILL_GRACE_S, MERGE_LOOKUP_BUDGET_S, MERGE_CALL_TIMEOUT_S,
# MERGE_RETRY_WAIT_S, and GitHub's own GITHUB_* variables.
set -euo pipefail

auth="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)"
echo "::add-mask::${auth#AUTHORIZATION: basic }"
source "$GITHUB_WORKSPACE/scripts/lib/retry.sh"   # retry_gh (#22828)
# `timeout` runs a program, not a shell function: export the retry helpers so the bounded `bash -c` below
# runs the same retry_gh, and a hung API read can never stall the loop.
export -f retry_transient retry_gh
export GH_TRANSIENT_ERE
state=infra
deadline=$((SECONDS + MERGE_LOOKUP_BUDGET_S))
for attempt in 1 2 3 4 5 6; do
  if [ "$attempt" -gt 1 ] && [ "$SECONDS" -ge "$deadline" ]; then
    echo "::warning title=pr-precheck::the merge lookup spent its ${MERGE_LOOKUP_BUDGET_S} s budget; the state stays ${state}"
    break
  fi
  # One read gives every fact the state depends on: GitHub's mergeability, the base the merge ref is built on and
  # the live head. A base other than main is refused by the API's own field, not by commit ancestry (squash
  # merges, #15036). Anything but exactly "<true|false|null> <ref> <40-hex head>" (a failed call, an error body
  # on stdout, empty output) is an unreadable GitHub: infra and retry, never read as a base other than main.
  if ! pr=$(timeout -k "$KILL_GRACE_S" "$MERGE_CALL_TIMEOUT_S" bash -c 'retry_gh api "$@"' pr-read \
        "repos/${GITHUB_REPOSITORY}/pulls/${PR_NUMBER}" --jq '"\(.mergeable) \(.base.ref) \(.head.sha)"' 2>/dev/null) \
      || ! [[ "$pr" =~ ^(true|false|null)\ [^[:space:]]+\ [0-9a-f]{40}$ ]]; then
    flat=${pr//[$'\r\n']/ }   # one line: a body line starting with `::` must never run as a workflow command
    flat=${flat:-no output}
    echo "::warning title=pr-precheck::attempt ${attempt}: could not read the pull request from the API (${flat:0:200})"
    pr="unknown unknown unknown"
  fi
  read -r mergeable base_ref live_head <<< "$pr"
  if [ "$base_ref" = unknown ]; then   # GitHub unreadable: not the PR's fault
    state=infra
    if [ "$attempt" -lt 6 ]; then sleep "$MERGE_RETRY_WAIT_S"; fi
    continue
  fi
  # The pins first: `mergeable` is only meaningful for the head and base this run was dispatched for.
  if [ "$live_head" != "$HEAD_SHA" ]; then
    echo "::error title=pr-precheck::the pull request head moved from the pinned commit to ${live_head}"; state=stale; break
  fi
  if [ "$base_ref" != main ]; then
    echo "::error title=pr-precheck::the pull request targets ${base_ref}, not main"; state=stale; break
  fi
  if [ "$mergeable" = "false" ]; then state=conflict; break; fi
  if ! timeout -k "$KILL_GRACE_S" "$MERGE_CALL_TIMEOUT_S" git -c http.extraheader="$auth" fetch --no-tags --quiet origin \
      "+refs/pull/${PR_NUMBER}/merge:refs/remotes/origin/pr-merge" "+refs/heads/main:refs/remotes/origin/main" 2>/dev/null; then
    [ "$state" = stale ] || state=infra   # no merge ref (yet): GitHub still computing it, or the fetch failed
    if [ "$attempt" -lt 6 ]; then sleep "$MERGE_RETRY_WAIT_S"; fi
    continue
  fi
  # Fetched in the same call as the ref, so `origin/main` is as new as the merge ref: a merge built on an
  # older main has a first parent that is not it (an ancestry check would accept that, #15036).
  if [ "$(git rev-parse origin/pr-merge^2)" = "$HEAD_SHA" ] && [ "$(git rev-parse origin/pr-merge^1)" = "$(git rev-parse origin/main)" ]; then
    state=ok; break
  fi
  state=stale
  if [ "$attempt" -lt 6 ]; then sleep "$MERGE_RETRY_WAIT_S"; fi   # no wait after the last try
done

echo "state=$state" >> "$GITHUB_OUTPUT"
echo "merge state: $state"
if [ "$state" = ok ]; then
  git checkout --quiet --detach origin/pr-merge
  # The main this merge is built on: the verdict refuses jobs that merged different ones.
  echo "main-sha=$(git rev-parse origin/main)" >> "$GITHUB_OUTPUT"
  echo "AUTOBOT_RATCHET_BASE_SHA=$(git rev-parse origin/main)" >> "$GITHUB_ENV"
fi
