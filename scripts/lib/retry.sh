#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The ONE shell retry for a command that fails transiently (#22803).
#
# The satellite dispatch and the cancel-run composite action each carried their own copy of this loop. Source
# this file instead of writing another:
#
#     source "$GITHUB_WORKSPACE/scripts/lib/retry.sh"
#     retry_transient 3 5 'HTTP 5[0-9]{2}' gh workflow run ...
#
# retry_transient MAX_ATTEMPTS BACKOFF_SECONDS TRANSIENT_ERE COMMAND [ARG...]
#   Runs COMMAND up to MAX_ATTEMPTS times. A failed run is retried only when its stdout or stderr matches
#   TRANSIENT_ERE (an extended regex); any other failure returns at once, as does the last attempt. The wait
#   before try N+1 is N * BACKOFF_SECONDS (linear). A transient pattern that matches everything (`.`) retries
#   any failure.
#   Streams: COMMAND's stdout and stderr are captured per attempt and kept apart. A failed attempt that will be
#   retried prints its stderr to stderr; the final attempt prints its stdout to stdout and its stderr to stderr,
#   so `out=$(retry_transient ...)` holds only the command's stdout.
#   Exit status: the final attempt's own exit status. Safe under `set -euo pipefail`: call it in an `if` or
#   as the right side of an assignment, as for any command that may fail.

retry_transient() {
  local max="$1" backoff="$2" pattern="$3" attempt=1 out err rc err_file
  shift 3
  err_file=$(mktemp)
  while true; do
    rc=0
    out=$("$@" 2>"${err_file}") || rc=$?
    err=$(cat "${err_file}")
    if [ "${rc}" -ne 0 ] && [ "${attempt}" -lt "${max}" ] && grep -Eq -- "${pattern}" <<<"${out}"$'\n'"${err}"; then
      [ -z "${err}" ] || echo "${err}" >&2
      echo "retry_transient: attempt ${attempt}/${max} of '$1' failed (exit ${rc}, transient); retrying" >&2
      sleep "$((attempt * backoff))"
      attempt=$((attempt + 1))
      continue
    fi
    break
  done
  rm -f "${err_file}"
  [ -z "${out}" ] || printf '%s\n' "${out}"
  [ -z "${err}" ] || echo "${err}" >&2
  return "${rc}"
}
