#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Host-wide memory admission for the self-hosted CI runners (#22975).
# Every runner service has the whole CI slice as its MemoryMax, so concurrent heavy jobs each assumed all of it
# and oversubscribed the slice (kernel OOM kills, exit 137). A heavy job takes a lease of the MB it needs before
# the heavy work and drops it after; a lease is admitted only while the sum of all leases fits CI_MEM_POOL_MB.
#
#   mem_lease.sh acquire <VAR>  queue, wait for room, record the lease, export CI_MEM_LEASED_MB to $GITHUB_ENV
#   mem_lease.sh release        drop this runner's lease and waiter row (idempotent)
#
# <VAR> names the lease size variable (CI_MEM_LEASE_SHARD_MB, CI_MEM_LEASE_FRONTEND_MB, ...); a bare whole number of MB
# is taken literally (manual use).
# The ledger is $CI_MEM_POOL_DIR/ledger, guarded by flock on $CI_MEM_POOL_DIR/lock, one row per line:
#   lease <runner> <MB> <epoch> <owner> <GITHUB_RUN_ID>/<GITHUB_JOB>     a granted lease
#   waiting <runner> <MB> <epoch> <owner>                                a queued request (epoch = when it queued)
# <runner> is RUNNER_NAME percent-encoded so a name with spaces keeps one field. <owner> is `pid:starttime` of the
# runner's Runner.Worker process (or `-` when none is found): a row whose owner is gone is reaped on every attempt, so
# a crashed job's lease frees at once. The max ages are the backstop. Admission is FIFO: a request is admitted only
# when it is the OLDEST live waiter and fits, so a large request is never starved by a stream of small ones.
# A runner runs one job at a time, so a new acquire first drops any lease the same runner still holds.
# Pool and lease size are per host (#23210): repository variables cannot differ per host, so a host may override
# them locally. Highest precedence first, and a malformed value (non-digits, 0, empty) falls through with a warning:
#   1. $CI_MEM_POOL_DIR/host.conf: plain KEY=VALUE lines for CI_MEM_POOL_MB and any CI_MEM_LEASE_*_MB (read, never
#      sourced; other keys, blank lines and # comments are ignored; the last line of a key wins). One file serves every
#      runner that shares the pool dir.
#   2. Runner-service env CI_HOST_MEM_POOL_MB and CI_HOST_<VAR minus its CI_ prefix>, e.g. CI_HOST_MEM_LEASE_SHARD_MB
#      (distinct names: the workflow's job-level CI_MEM_POOL_MB would shadow a same-named runner-service variable).
#   3. The workflow value: the CI_MEM_POOL_MB env, and for the lease the env variable <VAR> names.
# A lease override is per job: the key and variable are named by <VAR>, so a CI_MEM_LEASE_SHARD_MB override never
# changes the frontend or CodeQL lease. A literal `acquire <MB>` takes no override.
# Settings (set by the workflow; repository variables override them there):
#   CI_MEM_POOL_MB, CI_MEM_LEASE_POLL_S, CI_MEM_LEASE_TIMEOUT_S, CI_MEM_LEASE_MAX_AGE_S
#   CI_MEM_POOL_DIR (default $HOME/.ci-mem-pool), CI_HOST_MEM_POOL_MB, CI_HOST_MEM_LEASE_*_MB,
#   RUNNER_NAME, GITHUB_RUN_ID, GITHUB_JOB, GITHUB_ENV
#   CI_MEM_PEAK_POLL_S (optional, #23051): set, the job's real peak is sampled into $RUNNER_TEMP by scripts/ci/mem_peak.sh
#   from the grant to the release, and the release prints it next to the leased MB.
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
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
peak_file="${RUNNER_TEMP:-}/mem-peak"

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

# A whole number of MB above zero, short enough for shell arithmetic.
valid_mb() { [[ "$1" =~ ^[0-9]{1,9}$ ]] && (( 10#$1 > 0 )); }

trim() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  printf '%s' "${s%"${s##*[![:space:]]}"}"
}

# The value of KEY in host.conf (last line wins); status 1 when the file or the key is absent. Never sourced.
host_conf_value() {
  local file="$pool_dir/host.conf" k v found=1
  [[ -f "$file" ]] || return 1
  if [[ ! -r "$file" ]]; then
    echo "::warning::ignoring $file: it exists but cannot be read" >&2
    return 1
  fi
  while IFS='=' read -r k v || [[ -n "$k" ]]; do
    [[ "$(trim "$k")" == "$1" ]] && { host_val="$(trim "$v")"; found=0; }
  done <"$file"
  return "$found"
}

# Prints "<MB> <source>" for one setting: host.conf, then the CI_HOST_* env var, then the workflow value.
# A host value that is present but malformed is warned about and skipped. Every value is printed as plain decimal
# (`08192` is 8192, never an octal or an arithmetic error). The workflow value has nothing after it, so a malformed or
# zero one is an error (exit 1 of the calling substitution, which the caller's assignment propagates).
pick_mb() {
  local key="$1" host_env="$2" fallback="$3" host_val=""
  if host_conf_value "$key"; then
    valid_mb "$host_val" && { printf '%s host.conf' "$((10#$host_val))"; return 0; }
    echo "::warning::ignoring malformed $key='$host_val' in $pool_dir/host.conf" >&2
  fi
  if [[ -n "${!host_env+x}" ]]; then
    valid_mb "${!host_env}" && { printf '%s host-env' "$((10#${!host_env}))"; return 0; }
    echo "::warning::ignoring malformed $host_env='${!host_env}' from the runner environment" >&2
  fi
  valid_mb "$fallback" || { echo "::error::$key is '$fallback', not a positive whole number of MB" >&2; exit 1; }
  printf '%s workflow' "$((10#$fallback))"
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

# The sampler outlives this step, so it may hold none of its streams. It ends when report_peak removes its file, when a
# later acquire starts the file afresh, or with the job.
start_peak_sampler() {
  [[ -n "${CI_MEM_PEAK_POLL_S:-}" && -n "${RUNNER_TEMP:-}" ]] || return 0
  local generation
  generation="$(bash "$here/mem_peak.sh" begin "$peak_file")" || return 0
  nohup bash "$here/mem_peak.sh" sample "$peak_file" "$generation" </dev/null >/dev/null 2>&1 &
}

report_peak() {
  [[ -n "${CI_MEM_PEAK_POLL_S:-}" && -n "${RUNNER_TEMP:-}" ]] || return 0
  bash "$here/mem_peak.sh" report "$peak_file" "${CI_MEM_LEASED_MB:-?}" || true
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
      echo "::error::no ${mb} MB memory lease within ${CI_MEM_LEASE_TIMEOUT_S}s" \
        "(pool ${CI_MEM_POOL_MB} MB from ${pool_src}); ledger: $([[ -f "$ledger" ]] && tr '\n' ';' <"$ledger")" >&2
      exit 1
    fi
    sleep "$CI_MEM_LEASE_POLL_S"
  done
}

# Sets lease_mb and lease_src for the acquire argument: a whole number is literal, else the name of a lease variable.
resolve_lease() {
  local arg="$1" picked
  if valid_mb "$arg"; then
    lease_mb="$((10#$arg))" lease_src=literal
    return 0
  fi
  [[ "$arg" =~ ^CI_MEM_LEASE_[A-Z0-9_]+_MB$ ]] || {
    echo "::error::'$arg' is neither a positive whole number of MB nor a CI_MEM_LEASE_<NAME>_MB variable name" >&2
    exit 2
  }
  picked="$(pick_mb "$arg" "CI_HOST_${arg#CI_}" "${!arg:-}")"
  lease_mb="${picked%% *}" lease_src="${picked##* }"
}

acquire() {
  local start t0 mb lease_src lease_mb
  resolve_lease "${1:?usage: mem_lease.sh acquire <CI_MEM_LEASE_..._MB>}"
  mb="$lease_mb"
  [[ -n "${EPOCHREALTIME:-}" ]] || { echo "::error::mem_lease.sh acquire needs bash 5 (EPOCHREALTIME)" >&2; exit 2; }
  if (( mb > CI_MEM_POOL_MB )); then
    echo "::error::lease of ${mb} MB exceeds the whole pool of ${CI_MEM_POOL_MB} MB" >&2
    exit 1
  fi
  start="$(date +%s)" t0="$(now_us)"
  wait_for_room "$mb" "$start" "$t0"
  echo "::notice::memory lease of ${mb} MB (${lease_src}) acquired from a pool of ${CI_MEM_POOL_MB} MB (${pool_src})" \
    "after waiting $(( ($(now_us) - t0) / 1000000 ))s"
  echo "CI_MEM_LEASED_MB=${mb}" >>"${GITHUB_ENV:-/dev/null}"
  start_peak_sampler
}

# The pool size for this host; the later checks read it back through CI_MEM_POOL_MB.
resolve_pool() {
  local picked
  picked="$(pick_mb CI_MEM_POOL_MB CI_HOST_MEM_POOL_MB "$CI_MEM_POOL_MB")"
  CI_MEM_POOL_MB="${picked%% *}" pool_src="${picked##* }"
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
    acquire) owner="$(owner_token)"; resolve_pool; acquire "${2:-}" ;;
    release) report_peak; release ;;
    *) echo "usage: mem_lease.sh acquire <CI_MEM_LEASE_..._MB> | release" >&2; exit 2 ;;
  esac
}

main "$@"
