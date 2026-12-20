#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Per-runner-unit steps of scripts/provision-runner-host.sh (#23208): the systemd drop-in
# (memory ceiling, OOM policy, disk-backed /tmp) and the runner `.env`. Sourced.
#
# WHY: the default OOMPolicy=stop stops the whole runner service on one worker OOM. On a
# host whose /tmp is tmpfs, job temp files are charged to the runner cgroup as shmem and
# never freed (the root cause of the 2026-12-08 OOMs), so /tmp is bound to a disk dir that
# is wiped on every start. `-n auto` gives one ~2 GB worker per core, so the worker count
# is capped from the host's memory.

runner_units() {
  if [ -n "${RUNNER_UNITS:-}" ]; then printf '%s\n' $RUNNER_UNITS; return; fi
  systemctl list-unit-files 'actions.runner.*.service' --no-legend 2>/dev/null | awk '{print $1}'
}

unit_workdir() { systemctl show -p WorkingDirectory --value "$1" 2>/dev/null; }
unit_dropin() { echo "${RUNNER_SYSTEMD_DIR:-/etc/systemd/system}/$1.d/10-autobot-ci.conf"; }
unit_tmp_dir() { echo "${RUNNER_DISK_TMP_ROOT:-/var/tmp/autobot-runner-tmp}/${1%.service}"; }
tool_cache_dir() { echo "${RUNNER_TOOL_CACHE_DIR:-/opt/hostedtoolcache}"; }

# The drop-in's lines, one per row of the table in RUNNER_PROVISIONING.md.
dropin_lines() {
  local tmp
  tmp="$(unit_tmp_dir "$1")"
  printf '%s\n' \
    "MemoryMax=$(size_memory_max_mb)M" \
    "MemorySwapMax=$(size_swap_max_mb)M" \
    "OOMPolicy=continue" \
    "PrivateTmp=no" \
    "BindPaths=${tmp}:/tmp" \
    "ExecStartPre=+/usr/bin/find ${tmp} -mindepth 1 -delete"
}

dropin_content() { printf '[Service]\n%s' "$(dropin_lines "$1")"; }

env_pairs() {
  printf '%s\n' "PYTEST_XDIST_AUTO_NUM_WORKERS=$(size_xdist_workers)" "RUNNER_TOOL_CACHE=$(tool_cache_dir)"
}

check_unit_dropin() {
  local unit="$1" file line
  file="$(unit_dropin "$unit")"
  while IFS= read -r line; do
    if file_has_line "$file" "$line"; then ok "$unit: drop-in ${line%%=*} ($line)"
    else gap "$unit: drop-in is missing '$line' ($file)"; fi
  done < <(dropin_lines "$unit")
  [ -d "$(unit_tmp_dir "$unit")" ] && ok "$unit: disk /tmp dir exists" \
    || gap "$unit: disk /tmp dir $(unit_tmp_dir "$unit") does not exist"
}

check_unit_env() {
  local unit="$1" dir line
  dir="$(unit_workdir "$unit")"
  if [ -z "$dir" ] || [ ! -d "$dir" ]; then gap "$unit: runner directory not found"; return; fi
  while IFS= read -r line; do
    if file_has_line "$dir/.env" "$line"; then ok "$unit: runner .env ${line%%=*}"
    else gap "$unit: runner .env is missing '$line'"; fi
  done < <(env_pairs)
}

check_units() {
  local unit units
  units="$(runner_units)"
  if [ -z "$units" ]; then gap "no runner units found (actions.runner.*.service)"; return; fi
  for unit in $units; do check_unit_dropin "$unit"; check_unit_env "$unit"; done
}

apply_unit() {
  local unit="$1" dir line key
  if [ "$(cat "$(unit_dropin "$unit")" 2>/dev/null)" != "$(dropin_content "$unit")" ]; then
    put_file "$(unit_dropin "$unit")" "$(dropin_content "$unit")"
    DROPINS_CHANGED=1
  fi
  $SUDO mkdir -p "$(unit_tmp_dir "$unit")"
  dir="$(unit_workdir "$unit")"
  [ -d "$dir" ] || return 0
  while IFS= read -r line; do
    key="${line%%=*}"
    file_has_line "$dir/.env" "$line" && continue
    { grep -v "^${key}=" "$dir/.env" 2>/dev/null || true; echo "$line"; } | $SUDO tee "$dir/.env.new" >/dev/null
    # The rewrite keeps the runner's own owner and mode (the runner user reads this file), never root's.
    if [ -e "$dir/.env" ]; then
      $SUDO chown --reference="$dir/.env" "$dir/.env.new"
      $SUDO chmod --reference="$dir/.env" "$dir/.env.new"
    else
      $SUDO chown --reference="$dir" "$dir/.env.new"
    fi
    $SUDO mv "$dir/.env.new" "$dir/.env"
  done < <(env_pairs)
}

apply_units() {
  local unit
  DROPINS_CHANGED=0
  for unit in $(runner_units); do apply_unit "$unit"; done
  if [ "$DROPINS_CHANGED" -eq 1 ]; then
    $SUDO systemctl daemon-reload
    warn "drop-ins changed: restart the runner units when idle for them to take effect"
  fi
}
