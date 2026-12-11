#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Host-wide memory admission for the self-hosted CI runners (#22975).
# Every runner service has the whole CI slice as its MemoryMax, so concurrent heavy jobs each assumed all of it
# and oversubscribed the slice (kernel OOM kills, exit 137). A heavy job takes a lease of the MB it needs before
# the heavy work and drops it after; a lease is admitted only while the sum of all leases fits CI_MEM_POOL_MB.
#
#   mem_lease.sh acquire <MB>   wait for room, record the lease, export CI_MEM_LEASED_MB to $GITHUB_ENV
#   mem_lease.sh release        drop this runner's lease (idempotent)
#
# The ledger is $CI_MEM_POOL_DIR/ledger, one line per lease: <RUNNER_NAME> <MB> <epoch> <GITHUB_RUN_ID>/<GITHUB_JOB>,
# guarded by flock on $CI_MEM_POOL_DIR/lock. A runner runs one job at a time, so a new acquire first drops any lease
# the same RUNNER_NAME still holds (a crashed job's), and leases older than CI_MEM_LEASE_MAX_AGE_S are reaped.
# Settings (all set by the workflow; repository variables override them there):
#   CI_MEM_POOL_MB, CI_MEM_LEASE_POLL_S, CI_MEM_LEASE_TIMEOUT_S, CI_MEM_LEASE_MAX_AGE_S
#   CI_MEM_POOL_DIR (default $HOME/.ci-mem-pool), RUNNER_NAME, GITHUB_RUN_ID, GITHUB_JOB, GITHUB_ENV
set -euo pipefail

pool_dir="${CI_MEM_POOL_DIR:-$HOME/.ci-mem-pool}"
ledger="$pool_dir/ledger"
lockfile="$pool_dir/lock"

# Print the ledger minus this runner's lease and minus leases older than the max age.
live_leases() {
  local now="$1"
  [[ -f "$ledger" ]] || return 0
  awk -v me="$RUNNER_NAME" -v now="$now" -v max="$CI_MEM_LEASE_MAX_AGE_S" \
    '$1 != me && (now - $3) <= max' "$ledger"
}

# One admission attempt under the lock: exit 0 when the lease was written, 1 when the pool is full.
try_admit() {
  local mb="$1" now live used
  now="$(date +%s)"
  live="$(live_leases "$now")"
  used="$(awk '{s += $2} END {print s + 0}' <<<"$live")"
  if (( used + mb <= CI_MEM_POOL_MB )); then
    { [[ -z "$live" ]] || printf '%s\n' "$live"; printf '%s %s %s %s/%s\n' \
        "$RUNNER_NAME" "$mb" "$now" "${GITHUB_RUN_ID:-0}" "${GITHUB_JOB:-local}"; } >"$ledger.tmp"
    mv "$ledger.tmp" "$ledger"
    return 0
  fi
  { [[ -z "$live" ]] || printf '%s\n' "$live"; } >"$ledger.tmp"
  mv "$ledger.tmp" "$ledger"
  return 1
}

locked() { ( flock 9; "$@" ) 9>"$lockfile"; }

acquire() {
  local mb="${1:?usage: mem_lease.sh acquire <MB>}"
  [[ "$mb" =~ ^[0-9]+$ ]] || { echo "::error::lease size '$mb' is not a whole number of MB" >&2; exit 1; }
  if (( mb > CI_MEM_POOL_MB )); then
    echo "::error::lease of ${mb} MB exceeds the whole pool of ${CI_MEM_POOL_MB} MB" >&2
    exit 1
  fi
  local start waited
  start="$(date +%s)"
  until locked try_admit "$mb"; do
    waited=$(( $(date +%s) - start ))
    if (( waited >= CI_MEM_LEASE_TIMEOUT_S )); then
      echo "::error::no ${mb} MB memory lease within ${CI_MEM_LEASE_TIMEOUT_S}s (pool ${CI_MEM_POOL_MB} MB); ledger: $(tr '\n' ';' <"$ledger")" >&2
      exit 1
    fi
    sleep "$CI_MEM_LEASE_POLL_S"
  done
  waited=$(( $(date +%s) - start ))
  echo "::notice::memory lease of ${mb} MB acquired after waiting ${waited}s"
  echo "CI_MEM_LEASED_MB=${mb}" >>"${GITHUB_ENV:-/dev/null}"
}

drop_own() { live_leases "$(date +%s)" >"$ledger.tmp"; mv "$ledger.tmp" "$ledger"; }

release() {
  [[ -f "$ledger" ]] || return 0
  locked drop_own
  echo "memory lease released for ${RUNNER_NAME}"
}

main() {
  : "${RUNNER_NAME:?RUNNER_NAME must be set by the runner}"
  : "${CI_MEM_POOL_MB:?CI_MEM_POOL_MB must be set by the workflow}"
  : "${CI_MEM_LEASE_POLL_S:?CI_MEM_LEASE_POLL_S must be set by the workflow}"
  : "${CI_MEM_LEASE_TIMEOUT_S:?CI_MEM_LEASE_TIMEOUT_S must be set by the workflow}"
  : "${CI_MEM_LEASE_MAX_AGE_S:?CI_MEM_LEASE_MAX_AGE_S must be set by the workflow}"
  mkdir -p "$pool_dir"
  case "${1:-}" in
    acquire) acquire "${2:-}" ;;
    release) release ;;
    *) echo "usage: mem_lease.sh acquire <MB> | release" >&2; exit 2 ;;
  esac
}

main "$@"
