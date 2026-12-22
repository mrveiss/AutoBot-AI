#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Shared helpers for scripts/provision-runner-host.sh (#23208): reporting, host sizing and
# idempotent file writes. Sourced, never executed. The sizing defaults are overridable so
# one script serves a 16 GB laptop and a larger pool host.

RED=$'\033[0;31m'; GREEN=$'\033[0;32m'; YELLOW=$'\033[1;33m'; NC=$'\033[0m'
ok()   { echo "${GREEN}[OK]${NC} $*"; }
warn() { echo "${YELLOW}[--]${NC} $*"; }
bad()  { echo "${RED}[!!]${NC} $*"; }

missing=0
# Record one gap: a check that finds something absent calls this, never `exit`, so a
# single --check run reports every row.
gap() { bad "$*"; missing=1; }

host_mem_mb() { awk '/^MemTotal:/ {print int($2/1024)}' "${RUNNER_MEMINFO:-/proc/meminfo}"; }
host_cores() { echo "${RUNNER_CPU_CORES:-$(nproc)}"; }

# MemoryMax: what one runner unit may use. 90% of RAM leaves the OS its share.
size_memory_max_mb() { echo "${RUNNER_MEMORY_MAX_MB:-$(($(host_mem_mb) * 90 / 100))}"; }
size_swap_max_mb() { echo "${RUNNER_SWAP_MAX_MB:-$(($(host_mem_mb) / 4))}"; }

# `-n auto` starts one ~2 GB worker per core, so a host with fewer GB than cores OOMs. Cap
# the worker count at what MemoryMax holds (#23208).
size_xdist_workers() {
  local by_mem=$(($(size_memory_max_mb) / ${RUNNER_WORKER_MB:-2048})) cores
  cores="$(host_cores)"
  [ "$by_mem" -lt "$cores" ] && cores="$by_mem"
  [ "$cores" -lt 1 ] && cores=1
  echo "${RUNNER_XDIST_WORKERS:-$cores}"
}

file_has_line() { grep -qxF -- "$2" "$1" 2>/dev/null; }

# Write $2 to $1 through $SUDO, creating the directory. Idempotent callers check first.
put_file() {
  $SUDO mkdir -p "$(dirname "$1")"
  printf '%s\n' "$2" | $SUDO tee "$1" >/dev/null
}

pkg_installed() {
  dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q "install ok installed"
}
