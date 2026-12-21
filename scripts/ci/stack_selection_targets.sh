#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# The pytest targets of a stack-selected run (#23551): the selected test paths that sit under one of the given
# directories, one per line (nothing when none do). The caller appends the always-run guards itself.
#
#   stack_selection_targets.sh <selection-file> <dir> [<dir>...]
#
# A path outside every listed directory is dropped: the full run never collected it, so a selection must not add it.
set -uo pipefail

file="${1:?selection file}"
shift
while IFS= read -r path; do
  for dir in "$@"; do
    case "$path" in
      "${dir%/}"/*) echo "$path"; break ;;
    esac
  done
done < "$file"
exit 0
