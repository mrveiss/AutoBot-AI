#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The system interpreter step of scripts/provision-runner-host.sh (#15310). Sourced.
# See the header of that script for why the interpreter is installed and not fetched.

# Checked by name, not by `python3 --version`: the shared setup action resolves the
# versioned binary, and a host whose default python3 is 3.14 still fails if `python3.14`
# is absent from PATH.
check_python() {
  if ! command -v "$PY_BIN" >/dev/null 2>&1; then
    gap "$PY_BIN NOT on PATH — this is what fails CI jobs on this host"
    return
  fi
  ok "$PY_BIN present ($("$PY_BIN" --version 2>&1))"
  check_python_venv
}

# `python3.14 -m venv` is a separate package on Debian/Ubuntu and fails at USE time, so
# check it by creating one. NOT `-m venv --help`: that exits through argparse before
# create() runs, so a host missing ensurepip would pass it and fail the first real venv.
python_can_create_venv() {
  local probe rc=0
  probe="$(mktemp -d)" || return 1  # in a conditional `set -e` is off: an empty probe would create /v
  "$PY_BIN" -m venv "$probe/v" >/dev/null 2>&1 || rc=$?
  rm -rf "$probe"
  return "$rc"
}

check_python_venv() {
  if python_can_create_venv; then
    ok "$PY_BIN -m venv works (created and removed a throwaway venv)"
  else
    gap "$PY_BIN present but creating a venv fails — install python${PYTHON_VERSION}-venv"
  fi
}

# pip on the host is deliberately NOT checked: setup-python-ci builds a venv that brings
# its own pip, and a host pip would hit PEP 668's externally-managed guard anyway.

apply_python() {
  # The same ensurepip-level probe as the check: `-m venv --help` exits before create() runs, so a host
  # missing python-venv would pass it and never be repaired.
  command -v "$PY_BIN" >/dev/null 2>&1 && python_can_create_venv && return 0
  # Same PPA the rest of the platform uses (the deadsnakes step of install.sh), added only when no
  # deadsnakes source exists so a device-shipped repo is preserved.
  if grep -rqsE "deadsnakes" /etc/apt/sources.list.d/ 2>/dev/null; then
    ok "deadsnakes PPA already configured"
  else
    warn "adding deadsnakes PPA"
    $SUDO add-apt-repository -y ppa:deadsnakes/ppa
  fi
  $SUDO apt-get update -qq
  DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y -qq \
    "$PY_BIN" "${PY_BIN}-venv" "${PY_BIN}-dev"
}
