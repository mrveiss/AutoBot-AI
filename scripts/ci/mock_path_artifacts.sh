#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
# #14895: fail when a test run left a file or directory named after a mock in the tree. A MagicMock answers
# os.fspath() with "MagicMock/<name>/<id>", so code that takes one for a path creates that directory. git cannot
# show it: .gitignore names MagicMock/ so that it is never committed. This looks at the files instead.
# Usage: mock_path_artifacts.sh <tree>. Exit 0: none; 1: at least one, each named; 2: the tree cannot be searched.
set -u
tree="${1:?tree to search}"
if ! found="$(find "$tree" \( -name .git -o -name node_modules \) -prune -o \
  \( -name 'MagicMock*' -o -name 'AsyncMock*' -o -name 'NonCallable*Mock*' \
  -o -name '<Mock*' -o -name '<MagicMock*' -o -name '<AsyncMock*' -o -name '<NonCallable*Mock*' \) -print -prune)"; then
  echo "::error::could not search ${tree} for paths a test made from a mock"
  exit 2
fi
if [ -z "$found" ]; then
  echo "no path named after a mock under the tree"
  exit 0
fi
while IFS= read -r path; do
  echo "::error::a test created ${path#"$tree"/}: some code used a mock as a path (#14217)"
  find "$path" -mindepth 1 -maxdepth 2
done <<< "$found"
exit 1
