#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The ONE shared-hook sync gate (#17921), sourced by post-checkout and post-merge:
#   source "<repo>/scripts/lib/hook-sync-guard.sh"
#
# `.git/hooks` serves every worktree, so it may be installed only from the main
# checkout on the base branch. _hook_sync_skip_reason prints why this tree must
# NOT install, or nothing when it may. AUTOBOT_HOOK_SYNC_BRANCH (default main)
# changes the branch name only; the linked-worktree check cannot be overridden.
# shellcheck shell=bash

_hook_sync_skip_reason() {
    local git_dir common_dir branch want="${AUTOBOT_HOOK_SYNC_BRANCH:-main}"
    git_dir="$(git rev-parse --absolute-git-dir 2>/dev/null)" || { echo "not inside a git repository"; return; }
    common_dir="$(git rev-parse --git-common-dir 2>/dev/null)" || { echo "no git common dir"; return; }
    git_dir="$(cd "$git_dir" 2>/dev/null && pwd -P)"
    common_dir="$(cd "$common_dir" 2>/dev/null && pwd -P)"
    if [ -z "$git_dir" ] || [ "$git_dir" != "$common_dir" ]; then
        echo "this is a linked worktree, not the main checkout"
        return
    fi
    branch="$(git symbolic-ref --short -q HEAD 2>/dev/null)"
    if [ "$branch" != "$want" ]; then
        echo "the main checkout is on '${branch:-a detached HEAD}', not '$want'"
    fi
}
