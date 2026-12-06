#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Print the pre-commit scope flags for one run of the pre-commit gate (#22542, #20825, #15358).
#
# Called by _gate-precommit.yml. Env: IS_PULL_REQUEST ('true' for a dispatched pull request run), BASE_SHA
# (validated merge base of that pull request), PUSH_BEFORE_SHA (push `before`, or merge_group `base_sha`;
# empty for schedule and dispatch). Prints `--from-ref <sha> --to-ref HEAD` for a pull request and for a pushed
# range, else `--all-files`. A before SHA that is empty, all zeros, or cannot be fetched means no known range,
# so the repo-wide sweep runs. Git's own progress goes to stderr; stdout carries only the flags.
set -euo pipefail

have_commit() {
  git cat-file -e "${1}^{commit}" 2>/dev/null || git fetch --no-tags --depth=1 origin "$1" >&2
}

if [ "${IS_PULL_REQUEST:-}" = "true" ]; then
  have_commit "${BASE_SHA}"
  echo "--from-ref ${BASE_SHA} --to-ref HEAD"
elif [ -n "${PUSH_BEFORE_SHA:-}" ] && [ -n "${PUSH_BEFORE_SHA//0/}" ] && have_commit "${PUSH_BEFORE_SHA}"; then
  echo "--from-ref ${PUSH_BEFORE_SHA} --to-ref HEAD"
else
  echo "--all-files"
fi
