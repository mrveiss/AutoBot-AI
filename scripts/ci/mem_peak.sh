#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# How much memory a leased CI job really used (#23051). A lease (scripts/ci/mem_lease.sh) states what a job may use;
# nothing recorded what it did use, so the lease sizes were guesses that make other jobs wait.
#
#   mem_peak.sh sample <file>            until <file> is gone: keep the highest reading in it, in MB
#   mem_peak.sh report <file> <leased>   print the peak next to the leased MB and remove <file>
#
# A reading is anon + shmem from the memory.stat of the job's own cgroup: the memory the kernel cannot drop, so the part
# that ends in an OOM kill. The page cache is left out, it shrinks by itself. The runner agent shares the cgroup and is counted.
# The figure is the highest of the readings, so a shorter spike can be higher; service containers are not in it.
# It only measures: a host without a readable cgroup v2 file gives no figure and never fails the job.
# Settings: CI_MEM_PEAK_POLL_S (seconds between readings), CI_MEM_LEASE_MAX_AGE_S (when to stop at the latest).
# Test overrides: CGROUP_ROOT (default /sys/fs/cgroup), PROC_ROOT (default /proc).
set -euo pipefail

used_mb() {
  awk '$1 == "anon" || $1 == "shmem" {sum += $2; seen = 1} END {if (!seen) exit 1; printf "%d", sum / 1048576}' "$1" 2>/dev/null
}

sample() {
  local file="$1" path stat used peak=-1
  path="$(sed -n 's/^0:://p' "${PROC_ROOT:-/proc}/self/cgroup" 2>/dev/null | head -n1 || true)"
  stat="${CGROUP_ROOT:-/sys/fs/cgroup}${path%/}/memory.stat"
  while [[ -e "$file" ]] && (( SECONDS < CI_MEM_LEASE_MAX_AGE_S )); do
    if used="$(used_mb "$stat")" && (( used > peak )); then
      peak="$used"
      # Swapped in whole, so a report never reads a half-written figure.
      printf '%s\n' "$peak" >"$file.new" && mv "$file.new" "$file"
    fi
    sleep "$CI_MEM_PEAK_POLL_S"
  done
}

report() {
  local file="$1" leased="$2" peak
  [[ -e "$file" ]] || return 0
  peak="$(<"$file")"
  rm -f "$file"
  if [[ "$peak" =~ ^[0-9]+$ ]]; then
    echo "::notice::highest sampled memory use ${peak} MB of the ${leased} MB leased"
  else
    echo "memory use was not measured: no readable cgroup memory.stat"
  fi
}

case "${1:-}" in
  sample) sample "${2:?usage: mem_peak.sh sample <file>}" ;;
  report) report "${2:?usage: mem_peak.sh report <file> <leased MB>}" "${3:-?}" ;;
  *) echo "usage: mem_peak.sh sample <file> | report <file> <leased MB>" >&2; exit 2 ;;
esac
