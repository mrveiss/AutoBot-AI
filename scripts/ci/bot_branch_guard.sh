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
# Usage: bot_branch_guard.sh <branch> <bot-author-email> <remote-head-sha-or-empty> <bot-login>
# Needs GH_TOKEN, GITHUB_REPOSITORY. Exit 0: the branch holds only bot work (or does not exist), overwrite it.
# Exit 3: hand commits are on it; the caller must NOT push (a warning and a job summary name the PR).
# A commit counts as the bot's only when BOTH its author email and its account login match.
# Any other exit is a failed lookup (including a branch longer than the compare API lists) and fails closed: an unknown branch is never overwritten.
#
# Why skip rather than merge main into the hand-edited head and re-run the repin: the hand commit usually
# EXISTS to change what the repin would write (it removed hand-pinned floors), so a regenerated result applied on
# top of it is a guess about the person's intent; the PR already carries their work and the next run, once it
# merges, regenerates from main.
set -euo pipefail
branch="${1:?branch}"
bot_email="${2:?bot author email}"
remote_head="${3-}"
bot_login="${4:?bot login}"

[ -n "${remote_head}" ] || exit 0   # no remote branch: nothing to overwrite

# shellcheck source=../lib/retry.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/retry.sh"

# Authors of the commits on the remote head that main lacks: the compare API needs no history in the clone.
# Each page leads with a `total <n>` line (the API's own count); the listing is capped (250 commits), so a count that
# differs from what was listed means commits were NOT seen: fail closed (exit 4), never read it as "no hand commit".
rows="$(retry_gh api "repos/${GITHUB_REPOSITORY}/compare/main...${remote_head}?per_page=100" --paginate \
  --jq '"total \(.total_commits)", (.commits[] | "\(.sha[0:10]) \(.commit.author.email) \(.author.login // "")")')"
total="$(awk '$1 == "total" {print $2; exit}' <<<"${rows}")"
listed="$(awk '$1 != "total" && NF {n++} END {print n + 0}' <<<"${rows}")"
if [ -z "${total}" ] || [ "${total}" != "${listed}" ]; then
  echo "::error::compare listed ${listed} of ${total:-?} commits on ${branch}; cannot prove it holds only bot commits"
  exit 4
fi
foreign="$(awk -v e="${bot_email}" -v l="${bot_login}" '$1 != "total" && NF && ($2 != e || $3 != l) {print $1}' <<<"${rows}" | paste -sd ' ' -)"
[ -n "${foreign}" ] || exit 0

pr="$(retry_gh pr list --head "${branch}" --state open --json number --jq '.[0].number // empty')"
pr_ref="${pr:+#${pr}}"
msg="${branch} holds hand commits (${foreign}); not overwritten. Open PR: ${pr_ref:-none}. Merge or finish it; the next run regenerates from main."
echo "::warning::${msg}"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  printf '### Re-pin skipped\n\n%s\n' "${msg}" >> "${GITHUB_STEP_SUMMARY}"
fi
exit 3
