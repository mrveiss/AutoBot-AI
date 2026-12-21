#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Prints how many non-merge commits exist on release that main lacks, NOT counting the release process's own
# changelog commits (#18958): release.yml opens the changelog PR into release and squash-merges it, so every release
# adds one non-merge commit that main never has, and the "committed straight to release" guard of
# sync-main-to-release.yml then blocked every later sync. Only a commit that BOTH carries the release changelog
# subject AND touches nothing but CHANGELOG.md and changelog/** is the release process's; a hand-made commit on release
# (any other subject, or the same subject touching other files) still counts.
#
# Usage: release_divergent_count.sh [MAIN_REF [RELEASE_REF]]   (default origin/main origin/release)
set -euo pipefail

readonly MAIN_REF="${1:-origin/main}" RELEASE_REF="${2:-origin/release}"
readonly SUBJECT_ERE='^chore\(release\): changelog( and fragments)? for [^[:space:]]+( \(#[0-9]+\))?$'
readonly PATHS_ERE='^(CHANGELOG\.md|changelog/.+)$'

# is_release_changelog_commit SHA: 0 when the subject matches and every changed path is a changelog path.
is_release_changelog_commit() {
  local sha=$1 others
  git log -1 --format=%s "$sha" | grep -Eq "$SUBJECT_ERE" || return 1
  others=$(git diff-tree --root --no-commit-id --name-only -r "$sha" | grep -Evc "$PATHS_ERE" || true)
  [ "$others" = 0 ]
}

count=0
while IFS= read -r sha; do
  [ -n "$sha" ] || continue
  is_release_changelog_commit "$sha" || count=$((count + 1))
done < <(git rev-list --no-merges "$MAIN_REF..$RELEASE_REF")
echo "$count"
