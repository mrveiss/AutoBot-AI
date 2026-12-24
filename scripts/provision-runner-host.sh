#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# provision-runner-host.sh — install what a self-hosted CI runner needs (#15310, #23208).
#
# Run ON a runner host. Idempotent: every step checks before acting, so a second
# run reports and changes nothing.
#
#   --check          report what is missing and exit non-zero if anything is; changes nothing
#   --apply          install what is missing
#   --laptop-power   also cover the laptop power step (lid, idle, sleep targets); opt-in
#
# WHY THIS EXISTS
#
# CI jobs moved onto the self-hosted runners failed at `Set up Python 3.14`.
# actions/setup-python resolves a version by downloading from
# actions/python-versions, which publishes builds for LTS Ubuntu only
# (22.04/24.04/26.04). On a non-LTS host there is nothing to fetch: that was
# #15313, when the runners were on 25.10. #15314 made the shared setup action
# fall back to the interpreter already on PATH — which only helps once that
# interpreter exists.
#
# A venv cannot supply it: `python3.14 -m venv` needs python3.14 to already be
# installed. The interpreter comes first, the venv second — the same order
# install.sh:396-406 and the backend ansible role already use on every other
# AutoBot host. This script applies that established step to runner hosts, which
# had no provisioning path of their own.
#
# The deadsnakes PPA is deliberate and matches the rest of the platform: it
# publishes for non-LTS releases, so the runner OS does not have to change.
#
# Beyond the interpreter (#23208) it provisions what shard load needs, per runner unit:
# the systemd drop-in (MemoryMax, MemorySwapMax, OOMPolicy=continue, disk-backed /tmp),
# the runner .env, the hosted-image packages and the tool-cache Python. The steps live in
# scripts/lib/runner_provision_*.sh; docs/developer/RUNNER_PROVISIONING.md says why each exists.

set -euo pipefail

PYTHON_VERSION="${RUNNER_PYTHON_VERSION:-3.14}"
PY_BIN="python${PYTHON_VERSION}"
MODE=""
LAPTOP=0
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

for arg in "$@"; do
  case "$arg" in
    --check) MODE=check ;;
    --apply) MODE=apply ;;
    --laptop-power) LAPTOP=1 ;;
    -h|--help) sed -n '8,15p' "$0"; exit 0 ;;
    *) MODE="" ; break ;;
  esac
done
if [ -z "$MODE" ]; then
  echo "usage: $(basename "$0") {--check|--apply} [--laptop-power]" >&2
  exit 2
fi

# shellcheck source=scripts/lib/runner_provision_common.sh
source "$HERE/lib/runner_provision_common.sh"
# shellcheck source=scripts/lib/runner_provision_python.sh
source "$HERE/lib/runner_provision_python.sh"
# shellcheck source=scripts/lib/runner_provision_units.sh
source "$HERE/lib/runner_provision_units.sh"
# shellcheck source=scripts/lib/runner_provision_host.sh
source "$HERE/lib/runner_provision_host.sh"

SUDO=""

run_checks() {
  missing=0
  check_python
  check_packages
  check_toolcache_python
  check_units
  [ "$LAPTOP" -eq 1 ] && check_laptop_power
  return 0
}

run_applies() {
  apply_python
  apply_packages
  apply_toolcache_python || missing=1
  apply_units
  [ "$LAPTOP" -eq 1 ] && apply_laptop_power
  return 0
}

run_checks
if [ "$MODE" = check ]; then
  if [ "$missing" -eq 0 ]; then ok "runner host is provisioned for CI"; exit 0; fi
  warn "re-run with --apply to install the missing pieces"
  exit 1
fi

if [ "$missing" -eq 0 ]; then ok "nothing to do"; exit 0; fi

if [ "$(id -u)" -ne 0 ] && ! command -v sudo >/dev/null 2>&1; then
  bad "need root or sudo to install packages"
  exit 1
fi
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

run_applies
# Verify by the same checks --check uses, not by trusting each command's exit status.
run_checks
if [ "$missing" -ne 0 ]; then
  bad "apply completed but the host is still missing pieces — see the lines above"
  exit 1
fi
ok "runner host is provisioned for CI"
