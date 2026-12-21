#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Run one pytest session whose tests exist to exercise real infrastructure, and fail on a skip (#22996, #22997).
#
# A skip reads as green, so a test that skips because the infrastructure is missing gives no signal on the run that
# lands code. Usage: pytest_no_skips.sh LABEL PYTEST_ARGS...   (`-rs` is added; LABEL names the group in errors)
# Fails when pytest fails, when it collects nothing (exit 5 is a vacuous pass here), or when any test is SKIPPED.
set -uo pipefail

label="${1:?usage: pytest_no_skips.sh LABEL PYTEST_ARGS...}"
shift
log=$(mktemp)
trap 'rm -f "$log"' EXIT

python -m pytest "$@" -rs -p no:cacheprovider 2>&1 | tee "$log"
status=${PIPESTATUS[0]}

if [ "$status" -ne 0 ]; then
  echo "::error title=${label}::pytest exited ${status}" >&2
  exit "$status"
fi
if grep -q '^SKIPPED' "$log"; then
  echo "::error title=${label}::a test was skipped; this group exists to run against real infrastructure (#22996)" >&2
  exit 1
fi
if ! grep -Eq '[0-9]+ passed' "$log"; then
  echo "::error title=${label}::no test passed; an empty group proves nothing" >&2
  exit 1
fi
