#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# The fast guards in CI (#20552, #18499): one home for how they are installed and run. ci.yml's short-check runs them
# on a landing stack, pr-precheck.yml's fast-guards job on one pull request before it joins a stack, so both judge alike.
#
#   pytest_guard_list.sh install        what the guards import, into the interpreter on PATH
#   pytest_guard_list.sh run <list>     the test files <list> names, one repo path per line, `#` starts a comment
#
# The three reach_* guards import the whole backend, so they stay with the suite.
set -euo pipefail

install_imports() {
  local pins
  pins="$(mktemp)"
  grep -E '^pytest(-asyncio|-xdist)?(==|$)' requirements-ci-test.txt > "$pins"
  python -m pip install -c constraints/shared.txt -r "$pins" pyyaml jinja2
}

run_list() {
  local list="$1" guards
  mapfile -t guards < <(sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^$/d' "$list" \
    | grep -vE '^repo_tests/reach_(declarations|roots_record|scope_claim)')
  # No argument would make pytest collect the whole repository.
  if [ "${#guards[@]}" -eq 0 ]; then
    echo "::error title=fast guards::${list} names no guard"
    return 1
  fi
  python -m pytest "${guards[@]}" -q -p no:cacheprovider -m "not reach_floor" --tb=short -n auto
}

case "${1:-}" in
  install) install_imports ;;
  run) run_list "${2:?the list of guard tests}" ;;
  *)
    echo "usage: pytest_guard_list.sh install | run <list>" >&2
    exit 2
    ;;
esac
