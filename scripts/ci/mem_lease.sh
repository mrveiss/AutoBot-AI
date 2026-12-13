#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Host-wide memory admission for the self-hosted CI runners (#22975).
# Every runner service has the whole CI slice as its MemoryMax, so concurrent heavy jobs each assumed all of it
# and oversubscribed the slice (kernel OOM kills, exit 137). A heavy job takes a lease of the MB it needs before
# the heavy work and drops it after; a lease is admitted only while the sum of all leases fits CI_MEM_POOL_MB.
#
#   mem_lease.sh acquire <MB>   queue, wait for room, record the lease, export CI_MEM_LEASED_MB to $GITHUB_ENV
#   mem_lease.sh release        drop this runner's lease and waiter row (idempotent)
#
# The ledger is $CI_MEM_POOL_DIR/ledger, guarded by flock on $CI_MEM_POOL_DIR/lock, one row per line:
#   lease <runner> <MB> <epoch> <owner> <GITHUB_RUN_ID>/<GITHUB_JOB>     a granted lease
#   waiting <runner> <MB> <epoch> <owner>                                a queued request (epoch = when it queued)
# <runner> is RUNNER_NAME percent-encoded so a name with spaces keeps one field. <owner> is `pid:starttime` of the
# runner's Runner.Worker process (or `-` when none is found): a row whose owner is gone is reaped on every attempt, so
# a crashed job's lease frees at once. The max ages are the backstop. Admission is FIFO: a request is admitted only
# when it is the OLDEST live waiter and fits, so a large request is never starved by a stream of small ones.
# A runner runs one job at a time, so a new acquire first drops any lease the same runner still holds.
# Settings (set by the workflow; repository variables override them there):
#   CI_MEM_POOL_MB, CI_MEM_LEASE_POLL_S, CI_MEM_LEASE_TIMEOUT_S, CI_MEM_LEASE_MAX_AGE_S
#   CI_MEM_POOL_DIR (default $HOME/.ci-mem-pool), RUNNER_NAME, GITHUB_RUN_ID, GITHUB_JOB, GITHUB_ENV
# Test hooks: PROC_ROOT (default /proc), CI_MEM_OWNER_COMM (default Runner.Worker).
# A lease's age counts from its admission, and its job's timeout-minutes bounds the time after admission (the per-step
# bounds do not bound their sum). CI_MEM_LEASE_MAX_AGE_S is therefore at least the longest heavy job's timeout, or the
# age backstop could reap a lease while its job still runs (pinned by repo_tests/ci_mem_lease_wiring_22975_test.py).
# The wait is measured on EPOCHREALTIME (microseconds), not whole-second epochs: a start just before a second
# boundary truncates down, so `date +%s` differences gave up to one poll interval early (#23053).
set -euo pipefail

pool_dir="${CI_MEM_POOL_DIR:-$HOME/.ci-mem-pool}"
ledger="$pool_dir/ledger"
lockfile="$pool_dir/lock"
proc="${PROC_ROOT:-/proc}"
owner_comm="${CI_MEM_OWNER_COMM:-Runner.Worker}"

encode() {
  local s="$1" out="" c i
  for ((i = 0; i < ${#s}; i++)); do
    c="${s:i:1}"
    case "$c" in [A-Za-z0-9._-]) out+="$c" ;; *) out+="$(printf '%%%02X' "'$c")" ;; esac
  done
  printf '%s' "$out"
}

# Fields of /proc/<pid>/stat after the parenthesised comm: [0]=state [1]=ppid ... [19]=starttime.
stat_fields() {
  local stat
  stat="$(<"$proc/$1/stat")" || return 1
  read -r -a fields <<<"${stat##*) }"
}

# Owner liveness assumes every runner service and the ledger share ONE pid namespace (the runner services run on
# one host, outside containers): a pid recorded by one runner is checked in /proc by another. A runner in its own pid
# namespace finds no Runner.Worker ancestor here and records `-`, which falls back to age-only reaping.
owner_token() {
  local pid=$$ fields=()
  while (( pid > 1 )) && [[ -r "$proc/$pid/comm" ]]; do
    if [[ "$(<"$proc/$pid/comm")" == "$owner_comm" ]]; then
      stat_fields "$pid" && { printf '%s:%s' "$pid" "${fields[19]}"; return 0; }
    fi
    stat_fields "$pid" || break
    pid="${fields[1]}"
  done
  printf -- '-'
}

owner_alive() {
  local fields=() pid="${1%%:*}"
  [[ "$1" == "-" ]] && return 0
  stat_fields "$pid" 2>/dev/null && [[ "${fields[19]}" == "${1##*:}" ]]
}

# A row is stale when its age passes its limit or its owner process is gone.
is_stale() {
  local kind="$1" epoch="$2" owner="$3" now="$4" limit="$CI_MEM_LEASE_MAX_AGE_S"
  [[ "$kind" == waiting ]] && limit=$(( CI_MEM_LEASE_TIMEOUT_S + 2 * CI_MEM_LEASE_POLL_S ))
  (( now - epoch > limit )) && return 0
  ! owner_alive "$owner"
}

# The ledger rows still live, minus this runner's own lease (a new acquire replaces it).
live_rows() {
  local now="$1" kind runner mb epoch owner rest
  [[ -f "$ledger" ]] || return 0
  while read -r kind runner mb epoch owner rest; do
    [[ -n "$kind" ]] || continue
    [[ "$kind" == lease && "$runner" == "$me" ]] && continue
    is_stale "$kind" "$epoch" "$owner" "$now" && continue
    printf '%s %s %s %s %s %s\n' "$kind" "$runner" "$mb" "$epoch" "$owner" "$rest"
  done <"$ledger"
}

write_ledger() {
  { [[ -z "$1" ]] || printf '%s\n' "$1"; } >"$ledger.tmp" && mv "$ledger.tmp" "$ledger" \
    || { echo "::error::cannot write the memory ledger $ledger" >&2; exit 3; }
}

# True when this runner is the oldest waiter and its request fits next to the granted leases.
admissible() {
  awk -v me="$me" -v mb="$1" -v pool="$CI_MEM_POOL_MB" \
    '$1 == "lease" {used += $3} $1 == "waiting" && head == "" {head = $2}
     END {exit !((head "") == (me "") && used + mb <= pool)}' <<<"$2"
}

# One attempt under the lock: 0 = lease written, 1 = keep waiting (the queue row is kept), 3 = ledger error.
try_admit() {
  local mb="$1" start="$2" now rows
  now="$(date +%s)"
  rows="$(live_rows "$now")"
  has_waiter "$rows" || rows+=$'\n'"waiting $me $mb $start $owner"
  if admissible "$mb" "$rows"; then
    rows="$(without_rows waiting <<<"$rows")"
    write_ledger "$rows"$'\n'"lease $me $mb $now $owner ${GITHUB_RUN_ID:-0}/${GITHUB_JOB:-local}"
    return 0
  fi
  write_ledger "$rows"
  return 1
}

locked() { ( flock 9; "$@" ) 9>"$lockfile"; }

# Field-literal, string-typed matches on the encoded runner name: it may contain `.`, which a grep pattern reads
# as any character, and may look numeric (`01` vs `1`), which awk would compare as numbers.
has_waiter() { awk -v me="$me" '$1 == "waiting" && ($2 "") == (me "") {found = 1} END {exit !found}' <<<"$1"; }

without_rows() { awk -v me="$me" -v kinds="$1" 'index(" " kinds " ", " " $1 " ") == 0 || ($2 "") != (me "")'; }

drop_own() { write_ledger "$(without_rows "lease waiting" <"$ledger")"; }

release() {
  [[ -f "$ledger" ]] || return 0
  locked drop_own
  echo "memory lease released for ${RUNNER_NAME}"
}

# Microseconds since the epoch, digits only, so the locale's decimal separator does not matter.
now_us() { printf '%s' "${EPOCHREALTIME//[!0-9]/}"; }

wait_for_room() {
  local mb="$1" start="$2" t0="$3" rc
  while :; do
    rc=0
    locked try_admit "$mb" "$start" || rc=$?
    (( rc == 0 )) && return 0
    (( rc == 1 )) || exit "$rc"
    if (( $(now_us) - t0 >= CI_MEM_LEASE_TIMEOUT_S * 1000000 )); then
      locked drop_own || true
      echo "::error::no ${mb} MB memory lease within ${CI_MEM_LEASE_TIMEOUT_S}s (pool ${CI_MEM_POOL_MB} MB); ledger: $([[ -f "$ledger" ]] && tr '\n' ';' <"$ledger")" >&2
      exit 1
    fi
    sleep "$CI_MEM_LEASE_POLL_S"
  done
}

acquire() {
  local mb="${1:?usage: mem_lease.sh acquire <MB>}" start t0
  [[ "$mb" =~ ^[0-9]+$ ]] || { echo "::error::lease size '$mb' is not a whole number of MB" >&2; exit 1; }
  [[ -n "${EPOCHREALTIME:-}" ]] || { echo "::error::mem_lease.sh acquire needs bash 5 (EPOCHREALTIME)" >&2; exit 2; }
  if (( mb > CI_MEM_POOL_MB )); then
    echo "::error::lease of ${mb} MB exceeds the whole pool of ${CI_MEM_POOL_MB} MB" >&2
    exit 1
  fi
  start="$(date +%s)" t0="$(now_us)"
  wait_for_room "$mb" "$start" "$t0"
  echo "::notice::memory lease of ${mb} MB acquired after waiting $(( ($(now_us) - t0) / 1000000 ))s"
  echo "CI_MEM_LEASED_MB=${mb}" >>"${GITHUB_ENV:-/dev/null}"
}

main() {
  : "${RUNNER_NAME:?RUNNER_NAME must be set by the runner}"
  : "${CI_MEM_POOL_MB:?CI_MEM_POOL_MB must be set by the workflow}"
  : "${CI_MEM_LEASE_POLL_S:?CI_MEM_LEASE_POLL_S must be set by the workflow}"
  : "${CI_MEM_LEASE_TIMEOUT_S:?CI_MEM_LEASE_TIMEOUT_S must be set by the workflow}"
  : "${CI_MEM_LEASE_MAX_AGE_S:?CI_MEM_LEASE_MAX_AGE_S must be set by the workflow}"
  me="$(encode "$RUNNER_NAME")"
  mkdir -p "$pool_dir"
  case "${1:-}" in
    acquire) owner="$(owner_token)"; acquire "${2:-}" ;;
    release) release ;;
    *) echo "usage: mem_lease.sh acquire <MB> | release" >&2; exit 2 ;;
  esac
}

main "$@"
