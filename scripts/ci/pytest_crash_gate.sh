#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Classify a shard's pytest exit (#23050). With --max-worker-restart=0 an xdist worker killed during collection
# ends the run with no tests run, which pytest reports as exit 5 ("no tests collected"): a crash that reads as an
# empty shard. This turns that into a named crash.
#
#   pytest_crash_gate.sh <pytest-exit-status> <pytest-log> [--empty-ok]
#
# Only a non-zero pytest status is classified, and only the exact lines xdist prints (anchored at the line start):
#   worker gwN crashed and worker restarting disabled            (report_line; no test known, e.g. collection)
#   =========== xdist: worker gwN crashed and worker restarting disabled ===========   (summary banner)
#   worker 'gwN' crashed while running '<nodeid>'                (the failure report; nodeid repr'd with ' or ")
# Any of them fails the step (exit 1). Otherwise the pytest status is returned unchanged; a bare exit 5 gets its own
# "empty shard" error unless --empty-ok (the caller tolerates and announces it).
set -euo pipefail

status="${1:?pytest exit status}"
log="${2:?pytest log path}"
empty_ok="${3:-}"

# One worker-id spelling for both the scan and the extraction: gwN, with or without the quotes repr() adds.
_WORKER="'?gw[0-9]+'?"
_LEAD="(=+ xdist: )?"
_CRASH="^${_LEAD}worker ${_WORKER} crashed (and worker restarting disabled|while running )"

crashed_ids() {
  grep -E "$_CRASH" "$log" | grep -oE 'gw[0-9]+' | sort -u || true
}

running_test() {
  sed -n -E -e "/^worker '?$1'? crashed while running (['\"])(.*)\\1[[:space:]]*\$/{s//\\2/p;q}" "$log"
}

describe_crashes() {
  local id what out=""
  for id in $(crashed_ids); do
    what="$(running_test "$id")"
    out+="${out:+; }${id} while running ${what:-nothing known (during collection)}"
  done
  printf '%s' "$out"
}

main() {
  local crashes=""
  [ "$status" -ne 0 ] && [ -f "$log" ] && crashes="$(describe_crashes)"
  if [ -n "$crashes" ]; then
    echo "::error::xdist worker crashed (pytest exit ${status}): ${crashes}. This is a crash, not an empty shard:" \
      "check the runner's OOM / cgroup memory events (memory.events oom_kill, kernel log)."
    return 1
  fi
  if [ "$status" -eq 5 ] && [ "$empty_ok" != "--empty-ok" ] && [ ! -f "$log" ]; then
    echo "::error::pytest exit 5 and the pytest log is missing - cannot tell a crash from an empty shard"
  elif [ "$status" -eq 5 ] && [ "$empty_ok" != "--empty-ok" ]; then
    echo "::error::pytest exit 5: no tests collected and no xdist worker crashed - this shard's split group is empty."
  fi
  return "$status"
}

main
