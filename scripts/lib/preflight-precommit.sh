#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Sourced by scripts/pr-preflight.sh: the two verify-precommit-config checks (#19468).
#
# Both checkers read what pre-commit printed. Called with no file they read stdin, so they failed on every
# branch, or waited forever on an open socket. This produces that output the way _gate-precommit.yml does and
# passes it as a file. Uses the caller's PY, BASE, require_check, skip_check and fail.

# The hooks CI's sweep leaves to another home. The same list as _gate-precommit.yml; a test holds them equal.
PREFLIGHT_SWEEP_SKIP="regen-generated-api-types-main,regen-generated-api-types-slm,black,isort,flake8,autoflake,mypy,bandit,insert-license,no-tracked-symlink,no-gitignore-shadow"

# Each gating hook at full scope, one id per run as pre-commit takes. A SKIP the caller set is left in place,
# so a skipped gating hook reports Skipped and the checker fails it.
preflight_gating_hooks() {
  local out ids id rc=0
  ids=$("$PY" pipeline-scripts/check_gating_precommit_hooks.py --print-ids) || return 1
  out=$(mktemp) || return 1
  for id in $ids; do
    "${PRECOMMIT[@]}" run --all-files "$id" --hook-stage manual >>"$out" 2>&1 || true
  done
  "$PY" pipeline-scripts/check_gating_precommit_hooks.py "$out" || rc=$?
  rm -f "$out"
  return "$rc"
}

# CI's pull request sweep: the range from the merge base. Leaves its exit code and Failed lines to the caller.
preflight_hooks_executed() {
  local out base rc=0
  base=$(git merge-base "$BASE" HEAD) || return 1
  out=$(mktemp) || return 1
  SKIP="$PREFLIGHT_SWEEP_SKIP${SKIP:+,$SKIP}" "${PRECOMMIT[@]}" run --from-ref "$base" --to-ref HEAD >"$out" 2>&1 ||
    PREFLIGHT_SWEEP_RC=$?
  "$PY" pipeline-scripts/check_precommit_hooks_executed.py "$out" || rc=$?
  PREFLIGHT_SWEEP_FAILED=$(grep -E 'Failed$' "$out")
  rm -f "$out"
  return "$rc"
}

# enforce-precommit carries no `paths:` key, so both take an empty filter. A check that cannot be run is
# reported as not run, never as passed or failed.
preflight_precommit_checks() {
  local gating="verify-precommit-config (gating hooks)" executed="verify-precommit-config (hooks executed)"
  PRECOMMIT=()
  if command -v pre-commit >/dev/null 2>&1; then
    PRECOMMIT=(pre-commit)
  elif "$PY" -c 'import pre_commit' >/dev/null 2>&1; then
    PRECOMMIT=("$PY" -m pre_commit)
  else
    skip_check "$gating" "pre-commit is not installed, so there is no output to check"
    skip_check "$executed" "pre-commit is not installed, so there is no output to check"
    return 0
  fi

  require_check "$gating" '' preflight_gating_hooks

  # The sweep runs fixer hooks, which would rewrite work that is not committed yet.
  if ! git diff --quiet HEAD --; then
    skip_check "$executed" "uncommitted changes, which the sweep's fixer hooks would rewrite -- commit first"
    return 0
  fi
  PREFLIGHT_SWEEP_RC=0 PREFLIGHT_SWEEP_FAILED=""
  require_check "$executed" '' preflight_hooks_executed
  if [ "$PREFLIGHT_SWEEP_RC" != "0" ]; then
    fail "verify-precommit-config (findings) -- CI fails on any hook finding (#22600)"
    printf '%s\n' "$PREFLIGHT_SWEEP_FAILED" | head -12 | sed 's/^/        /'
    git status --porcelain --untracked-files=no | sed 's/^/        rewritten: /'
  fi
}
