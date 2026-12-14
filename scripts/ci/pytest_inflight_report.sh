#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
# #23190: name the test each pytest worker was still running when its step ended.
# repo_tests/inflight_test_watch.py writes a worker's running node id to <dir>/<suite>/<worker> and empties the
# file when the test finishes, so a non-empty file is a test that never finished. Always exits 0; it reports, the
# step that timed out already failed the job.
set -u
dir="${1:?in-flight directory}"
stuck=0
for file in "$dir"/*/*; do
  [ -f "$file" ] || continue
  case "$file" in
    *.timeout)
      echo "::group::pytest ${file#"$dir"/} (timeout dump)"
      cat "$file"
      echo "::endgroup::"
      continue
      ;;
  esac
  node="$(tr -d '\r\n' < "$file")"
  worker="${file#"$dir"/}"
  if [ -n "$node" ]; then
    echo "::error::pytest ${worker} never finished: ${node}"
    stuck=$((stuck + 1))
  else
    echo "pytest ${worker}: no test in flight"
  fi
done
echo "in-flight report: ${stuck} unfinished test(s) under ${dir}"
exit 0
