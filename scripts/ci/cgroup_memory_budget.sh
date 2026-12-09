#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Memory budget for a memory-hungry CI tool (CodeQL) in MB (#22975).
# The tool sizes itself from total host memory, but a self-hosted runner service is capped by a
# systemd MemoryMax and several runners share one host, so the kernel OOM-kills the tool (exit 137).
# Budget = the tightest finite memory.max from the job's cgroup up to the root, or MemAvailable when
# none is finite, minus CI_MEMORY_RESERVE_MB. Writes ram=<MB> and threads=<n> to $GITHUB_OUTPUT.
# Test overrides: CGROUP_ROOT (default /sys/fs/cgroup), PROC_ROOT (default /proc).
set -euo pipefail

root="${CGROUP_ROOT:-/sys/fs/cgroup}"
proc="${PROC_ROOT:-/proc}"
reserve_mb="${CI_MEMORY_RESERVE_MB:?CI_MEMORY_RESERVE_MB must be set by the workflow}"

limit_bytes=""
path="$(sed -n 's/^0:://p' "$proc/self/cgroup" 2>/dev/null | head -n1 || true)"
while :; do
  f="$root${path%/}/memory.max"
  if [[ -r "$f" ]]; then
    v="$(tr -d '[:space:]' <"$f")"
    if [[ "$v" =~ ^[0-9]+$ ]] && { [[ -z "$limit_bytes" ]] || (( v < limit_bytes )); }; then
      limit_bytes="$v"
    fi
  fi
  [[ -z "$path" || "$path" == "/" ]] && break
  path="${path%/*}"
done

if [[ -n "$limit_bytes" ]]; then
  total_mb=$(( limit_bytes / 1024 / 1024 ))
else
  total_mb=$(( $(awk '/^MemAvailable:/ {print $2}' "$proc/meminfo") / 1024 ))
fi
ram_mb=$(( total_mb - reserve_mb ))
(( ram_mb > 0 )) || { echo "memory budget ${ram_mb} MB (limit ${total_mb} MB, reserve ${reserve_mb} MB) is not positive" >&2; exit 1; }
threads="${CI_THREADS:-$(nproc)}"

echo "memory budget: ${ram_mb} MB (limit ${total_mb} MB - reserve ${reserve_mb} MB), threads ${threads}"
echo "ram=${ram_mb}" >>"${GITHUB_OUTPUT:-/dev/stdout}"
echo "threads=${threads}" >>"${GITHUB_OUTPUT:-/dev/stdout}"
