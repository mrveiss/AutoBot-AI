#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The ONE shell retry for a command that fails transiently (#22803).
#
# The satellite dispatch and the cancel-run composite action each carried their own copy of this loop. Source
# this file instead of writing another:
#
#     source "$GITHUB_WORKSPACE/scripts/lib/retry.sh"
#     retry_transient 3 5 'HTTP 5[0-9]{2}' gh workflow run ...
#
# retry_transient MAX_ATTEMPTS BACKOFF_SECONDS TRANSIENT_ERE COMMAND [ARG...]
#   Runs COMMAND up to MAX_ATTEMPTS times. A failed run is retried only when its stdout or stderr matches
#   TRANSIENT_ERE (an extended regex); any other failure returns at once, as does the last attempt. The wait
#   before try N+1 is N * BACKOFF_SECONDS (linear). A transient pattern that matches everything (`.`) retries
#   any failure.
#   Streams: COMMAND's stdout and stderr are captured per attempt and kept apart. A failed attempt that will be
#   retried prints its stderr to stderr; the final attempt prints its stdout to stdout and its stderr to stderr,
#   so `out=$(retry_transient ...)` holds only the command's stdout.
#   Exit status: the final attempt's own exit status. Safe under `set -euo pipefail`: call it in an `if` or
#   as the right side of an assignment, as for any command that may fail.
#   RETRY_RATE_LIMITED_ERE (optional; retry_gh sets it, #22968): a failure matching it is a spent API quota, not a
#   transient error. An installation limit resets hourly, so a retry seconds later cannot help: the loop stops at
#   once and prints `::error title=rate limited::...`, so the job reads as rate limited, not as a code failure.
#   The exit status stays the command's own.
#   RETRY_LANDED_FN (optional, for a command that is NOT idempotent, such as a workflow dispatch): the name of a
#   function that returns 0 when the earlier attempt's effect is already in place, 1 when it is not, and 2 or more
#   when it cannot tell (its own lookup failed). It runs after the wait and before each repeat; on 0 the repeat is
#   skipped and retry_transient returns 0; on 2 or more the repeat is skipped too, as it could duplicate the
#   effect, and retry_transient returns the failed attempt's own status. Set it on the call
#   (`RETRY_LANDED_FN=fn retry_transient ...`); it is not passed on to the commands the function itself runs.

retry_transient() {
  local max="$1" backoff="$2" pattern="$3" attempt=1 out err rc err_file landed_fn="${RETRY_LANDED_FN:-}" landed_rc
  local RETRY_LANDED_FN="" rate_ere="${RETRY_RATE_LIMITED_ERE:-}" rate_limited=0
  local RETRY_RATE_LIMITED_ERE=""
  shift 3
  err_file=$(mktemp)
  while true; do
    rc=0
    out=$("$@" 2>"${err_file}") || rc=$?
    err=$(cat "${err_file}")
    if [ "${rc}" -ne 0 ] && [ -n "${rate_ere}" ] && grep -Eq -- "${rate_ere}" <<<"${out}"$'\n'"${err}"; then
      rate_limited=1
      break
    fi
    if [ "${rc}" -ne 0 ] && [ "${attempt}" -lt "${max}" ] && grep -Eq -- "${pattern}" <<<"${out}"$'\n'"${err}"; then
      [ -z "${err}" ] || echo "${err}" >&2
      echo "retry_transient: attempt ${attempt}/${max} of '$1' failed (exit ${rc}, transient); retrying" >&2
      sleep "$((attempt * backoff))"
      if [ -n "${landed_fn}" ]; then
        landed_rc=0
        "${landed_fn}" || landed_rc=$?
        if [ "${landed_rc}" -eq 0 ]; then
          echo "retry_transient: the failed attempt had taken effect (${landed_fn}); not repeating it" >&2
          rc=0 out="" err=""
          break
        elif [ "${landed_rc}" -ge 2 ]; then
          echo "retry_transient: cannot tell whether the failed attempt took effect (${landed_fn} failed); not repeating it" >&2
          err=""
          break
        fi
      fi
      attempt=$((attempt + 1))
      continue
    fi
    break
  done
  rm -f "${err_file}"
  [ -z "${out}" ] || printf '%s\n' "${out}"
  [ -z "${err}" ] || echo "${err}" >&2
  if [ "${rate_limited}" -eq 1 ]; then
    echo "::error title=rate limited::'$1' hit the GitHub API rate limit (attempt ${attempt}); the quota resets hourly, so it is not retried. This is a spent quota, not a code failure: re-run after the reset." >&2
  fi
  return "${rc}"
}

# GH_TRANSIENT_ERE: the ONE definition of what a transient `gh` failure looks like (#22828): a server error or
# secondary rate limit (HTTP 5xx / 429), a timeout, or a network, DNS or TLS failure. `gh` exits 1 for every error, so the
# class is read off its message. No other file may carry a copy of this pattern;
# scripts/lib/gh_retry.py (the Python `retry_gh`, #22830) READS it from here.
GH_TRANSIENT_ERE='HTTP (5[0-9]{2}|429)|secondary rate limit|timed? ?out|connection (reset|refused)|unexpected EOF|: EOF$'
GH_TRANSIENT_ERE="${GH_TRANSIENT_ERE}|TLS handshake|tls: "
GH_TRANSIENT_ERE="${GH_TRANSIENT_ERE}|Temporary failure|could not resolve|error connecting|no such host"
GH_TRANSIENT_ERE="${GH_TRANSIENT_ERE}|server misbehaving|deadline exceeded"

# GH_RATE_LIMITED_ERE: the ONE definition of a spent primary API quota (#22968). It is NOT transient: the
# installation limit resets hourly, so the 5 tries of retry_gh (about 50 s) cannot outlast it. retry_gh stops on it
# and fails with a distinct `::error title=rate limited` line. scripts/lib/gh_retry.py READS it from here.
GH_RATE_LIMITED_ERE='API rate limit (already )?exceeded'

# retry_gh GH_ARGS...
#   `gh GH_ARGS...` through retry_transient with GH_TRANSIENT_ERE: GH_RETRY_ATTEMPTS tries (default 5), waiting
#   GH_RETRY_BACKOFF_SECONDS * attempt between them (default 5; a test that fakes a 502 sets it to 0). EVERY `gh`
#   call in a workflow, composite action or CI script goes through this, so one GitHub 502 does not fail a job
#   (repo_tests/gh_calls_go_through_retry_test.py enforces it). A call that is NOT safe to repeat (it creates a
#   comment, so a 502 that arrives after the server acted would duplicate it) stays bare and carries a
#   `# gh-no-retry: <reason>` comment. Same streams and exit status as retry_transient.
retry_gh() {
  RETRY_RATE_LIMITED_ERE="${GH_RATE_LIMITED_ERE}" retry_transient "${GH_RETRY_ATTEMPTS:-5}" "${GH_RETRY_BACKOFF_SECONDS:-5}" "${GH_TRANSIENT_ERE}" gh "$@"
}

# Appends to the caller's `edit_args` array the `gh pr edit` arguments that re-apply the --label and --milestone
# found in "$@" (see retry_gh_pr_create).
_pr_create_edit_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --label=*) edit_args+=(--add-label "${1#--label=}") ;;
      --milestone=*) edit_args+=(--milestone "${1#--milestone=}") ;;
      --label | -l) [ "$#" -ge 2 ] || break; edit_args+=(--add-label "$2"); shift ;;
      --milestone | -m) [ "$#" -ge 2 ] || break; edit_args+=(--milestone "$2"); shift ;;
    esac
    shift
  done
}

# Prints the --base/-B value found in "$@" (`--base value` or `--base=value`), or nothing (the repository default).
_pr_create_base() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --base=*) echo "${1#--base=}"; return ;;
      --base | -B) [ "$#" -ge 2 ] && echo "$2"; return ;;
    esac
    shift
  done
}

# _pr_recovery_base "$@": prints the base `gh pr create "$@"` targets: the --base/-B value, else the repository
# default branch resolved explicitly (`gh repo view`). Fails, printing nothing, when it cannot be resolved, so the
# recovery never guesses a base.
_pr_recovery_base() {
  local base
  base=$(_pr_create_base "$@")
  [ -n "${base}" ] || base=$(retry_gh repo view --json defaultBranchRef --jq .defaultBranchRef.name) || return 1
  [ -n "${base}" ] && echo "${base}"
}

# _open_pr_for HEAD BASE: prints "<number> <url>" of the open pull request from HEAD into BASE. Fails when none
# matches, so a pull request of the same head into ANOTHER base is never taken for the one the failed create
# would have made.
_open_pr_for() {
  local found
  found=$(retry_gh pr list --head "$1" --base "$2" --state open --json number,url \
    --jq '.[0] // empty | "\(.number) \(.url)"') || return 1
  [ -n "${found}" ] && echo "${found}"
}

# retry_gh_pr_create HEAD [GH_PR_CREATE_ARGS...]
#   `gh pr create --head HEAD ...` through retry_gh, safe to repeat: when an earlier attempt created the pull
#   request but its 502 reply was lost, the repeat fails with "a pull request for branch ... already exists",
#   which is not transient. That failure is read as success only for the open pull request from HEAD into the
#   requested --base (the repository default branch, resolved through `gh repo view`, when none was given; unresolved
#   means no recovery); a pull request of the same head into another base does not
#   count. Its URL is printed on stdout and the exit status is 0, so a caller's `pr merge --auto` or green job is not lost. Any other failure keeps
#   its stderr and exit status. Same streams as `gh pr create` otherwise (the URL on stdout).
#   `gh pr create` applies --label and --milestone as follow-up calls after the pull request exists, so an attempt
#   that was cut off may have left it without them. On the "already exists" path they are applied again from the
#   caller's own arguments (`gh pr edit --add-label ... --milestone ...`, idempotent); only --label/-l and
#   --milestone/-m are read, in `--flag value` or `--flag=value` form. A failed re-apply is a non-zero status.
retry_gh_pr_create() {
  local head="$1" out url number found base rc=0 err_file recovered=0 edit_args=()
  shift
  err_file=$(mktemp)
  out=$(retry_gh pr create --head "${head}" "$@" 2>"${err_file}") || rc=$?
  if [ "${rc}" -ne 0 ] && grep -q 'already exists' "${err_file}" \
    && base=$(_pr_recovery_base "$@") && found=$(_open_pr_for "${head}" "${base}"); then
    number="${found%% *}" url="${found#* }"
    echo "retry_gh_pr_create: pull request #${number} for '${head}' already exists (created earlier or by this call's lost attempt); using it" >&2
    out="${url}" rc=0 recovered=1
    _pr_create_edit_args "$@"
    if [ "${#edit_args[@]}" -gt 0 ] && ! retry_gh pr edit "${number}" "${edit_args[@]}" >&2; then
      echo "retry_gh_pr_create: could not apply the requested labels or milestone to #${number}" >&2
      rc=1
    fi
  fi
  [ "${recovered}" -eq 1 ] || cat "${err_file}" >&2
  rm -f "${err_file}"
  [ -z "${out}" ] || printf '%s\n' "${out}"
  return "${rc}"
}
