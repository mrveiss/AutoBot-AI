#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# How much memory a leased CI job really used (#23051). A lease (scripts/ci/mem_lease.sh) states what a job may use;
# nothing recorded what it did use, so the lease sizes were guesses that make other jobs wait.
#
#   mem_peak.sh begin <file>             start <file> afresh and print the generation that may now write it
#   mem_peak.sh sample <file> <gen>      while <file> is <gen>'s: keep the highest reading in it, in MB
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

# <file> holds "<generation> <peak MB, or ->". Every write and the removal happen under one lock, so a reading that was
# in flight can neither bring back a reported file nor land in a later lease's.
locked() {
  local file="$1"
  shift
  ( flock 9 && "$@" ) 9>"$file.lock"
}

owns() {
  local owner rest
  [[ -e "$1" ]] && read -r owner rest 2>/dev/null <"$1" && [[ "$owner" == "$2" ]]
}

# Swapped in whole, so nothing ever reads a half-written figure.
put() { printf '%s %s\n' "$2" "$3" >"$1.new" && mv "$1.new" "$1"; }

publish() { owns "$1" "$2" && put "$@"; }

# Prints the peak and removes the file.
take() {
  local owner="" peak=""
  read -r owner peak <"$1" || true
  rm -f "$1"
  printf '%s' "$peak"
}

begin() {
  local generation="$$.$RANDOM.${EPOCHREALTIME:-$SECONDS}"
  locked "$1" put "$1" "$generation" - && printf '%s' "$generation"
}

sample() {
  local file="$1" generation="$2" path stat used peak=-1
  path="$(sed -n 's/^0:://p' "${PROC_ROOT:-/proc}/self/cgroup" 2>/dev/null | head -n1 || true)"
  stat="${CGROUP_ROOT:-/sys/fs/cgroup}${path%/}/memory.stat"
  while owns "$file" "$generation" && (( SECONDS < CI_MEM_LEASE_MAX_AGE_S )); do
    if used="$(used_mb "$stat")" && (( used > peak )); then
      peak="$used"
      locked "$file" publish "$file" "$generation" "$peak" || true
    fi
    sleep "$CI_MEM_PEAK_POLL_S"
  done
}

report() {
  local file="$1" leased="$2" peak
  [[ -e "$file" ]] || return 0
  peak="$(locked "$file" take "$file")"
  if [[ "$peak" =~ ^[0-9]+$ ]]; then
    echo "::notice::highest sampled memory use ${peak} MB of the ${leased} MB leased"
  else
    echo "memory use was not measured: no readable cgroup memory.stat"
  fi
}

case "${1:-}" in
  begin) begin "${2:?usage: mem_peak.sh begin <file>}" ;;
  sample) sample "${2:?usage: mem_peak.sh sample <file> <generation>}" "${3:?missing generation}" ;;
  report) report "${2:?usage: mem_peak.sh report <file> <leased MB>}" "${3:-?}" ;;
  *) echo "usage: mem_peak.sh begin <file> | sample <file> <generation> | report <file> <leased MB>" >&2; exit 2 ;;
esac
