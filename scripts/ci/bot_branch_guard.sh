#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Never force-push over a human's commit on an automation branch (#22910).
#
# The repin workflows regenerate their bot branch from main and force-push it. When a person has pushed a
# commit onto that branch (a hand completion of the bot's PR), the regeneration silently destroyed it. This
# lists the commits on the remote branch that are not on main and refuses when any is not authored by the bot.
#
# Usage: bot_branch_guard.sh <branch> <bot-author-email> <remote-head-sha-or-empty>
# Needs GH_TOKEN, GITHUB_REPOSITORY. Exit 0: the branch holds only bot work (or does not exist), overwrite it.
# Exit 3: hand commits are on it; the caller must NOT push (a warning and a job summary name the PR).
# Any other exit is a failed lookup and fails closed: an unknown branch is never overwritten.
#
# Why skip rather than merge main into the hand-edited head and re-run the repin: the hand commit usually
# EXISTS to change what the repin would write (it removed hand-pinned floors), so a regenerated result applied on
# top of it is a guess about the person's intent; the PR already carries their work and the next run, once it
# merges, regenerates from main.
set -euo pipefail
branch="${1:?branch}"
bot_email="${2:?bot author email}"
remote_head="${3-}"

[ -n "${remote_head}" ] || exit 0   # no remote branch: nothing to overwrite

# shellcheck source=../lib/retry.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/retry.sh"

# Authors of the commits on the remote head that main lacks: the compare API needs no history in the clone.
authors="$(retry_gh api "repos/${GITHUB_REPOSITORY}/compare/main...${remote_head}" --paginate \
  --jq '.commits[] | "\(.sha[0:10]) \(.commit.author.email)"')"
foreign="$(awk -v bot="${bot_email}" '$2 != bot {print $1}' <<<"${authors}" | paste -sd ' ' -)"
[ -n "${foreign}" ] || exit 0

pr="$(retry_gh pr list --head "${branch}" --state open --json number --jq '.[0].number // empty')"
msg="${branch} holds hand commits (${foreign}); not overwritten. Open PR: ${pr:+#${pr}}${pr:-none}. Merge or finish it; the next run regenerates from main."
echo "::warning::${msg}"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  printf '### Re-pin skipped\n\n%s\n' "${msg}" >> "${GITHUB_STEP_SUMMARY}"
fi
exit 3
