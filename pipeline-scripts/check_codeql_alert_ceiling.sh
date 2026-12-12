#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Fail when the repository carries more open CodeQL alerts than its ceiling.
#
# The ceiling and the reasoning live in pipeline-scripts/codeql_alert_ceiling.txt.
# Short version: CodeQL already found the defects (#17300); nothing required
# anyone to adjudicate them, so 111 accumulated and an arbitrary file write hid
# among them. This makes the backlog unable to grow (#15333).
#
# FAIL-CLOSED. Every way of not getting an answer is a failure, never a pass:
# no token, an API error, a non-numeric body. "Could not look" and "found
# nothing" must not produce the same green tick — that confusion is the whole
# reason this file exists.

set -uo pipefail

# shellcheck source=scripts/lib/retry.sh
source "$(dirname "${BASH_SOURCE[0]}")/../scripts/lib/retry.sh"   # retry_gh: one GitHub 502 must not fail the gate (#22828)

CEILING_FILE="${CEILING_FILE:-pipeline-scripts/codeql_alert_ceiling.txt}"
REPO="${GITHUB_REPOSITORY:-mrveiss/AutoBot-AI}"

fail() { printf '[codeql-ceiling] FAIL: %s\n' "$*" >&2; exit 1; }

[ -r "$CEILING_FILE" ] || fail "no ceiling file at '$CEILING_FILE' — refusing to report a pass on an unrun check"

# Exactly one value, and outer whitespace only. `head -1` accepted a file with a
# second number silently below the first, and `tr -d [:space:]` turned "9 0"
# into "90" -- both make a malformed ceiling into a MORE permissive one, which
# is the direction that matters (#17303 review).
mapfile -t ceiling_values < <(grep -vE '^[[:space:]]*(#|$)' "$CEILING_FILE")
[ "${#ceiling_values[@]}" -eq 1 ] \
  || fail "expected exactly one value in $CEILING_FILE, found ${#ceiling_values[@]}: ${ceiling_values[*]}"
ceiling="${ceiling_values[0]}"
ceiling="${ceiling#"${ceiling%%[![:space:]]*}"}"   # trim leading
ceiling="${ceiling%"${ceiling##*[![:space:]]}"}"   # trim trailing -- OUTER only, so "9 0" stays "9 0" and is rejected
[[ "$ceiling" =~ ^[0-9]+$ ]] || fail "ceiling '${ceiling_values[0]}' in $CEILING_FILE is not a number"

# THE REF UNDER TEST, not the default branch (#18065). Without a `ref` the API
# answers for the DEFAULT BRANCH, so this gate counted main's backlog whatever
# the pull request contained. That made it unable to validate the one thing it
# demands: a PR that removes an alert still read main's count and still failed,
# so the only way to go green was to be merged already. Three fixes were
# attempted against a check that could not see any of them.
#
# On a `pull_request` run GITHUB_REF is `refs/pull/<n>/merge`, which is the ref
# CodeQL uploads a PR analysis against; on a push it is `refs/heads/<branch>`.
# ALERT_REF overrides both, for local runs and for the tests.
ALERT_REF="${ALERT_REF:-${GITHUB_REF:-}}"

alerts_query="repos/${REPO}/code-scanning/alerts?state=open&per_page=100"

# NEW ALERTS AGAINST THE DEFAULT BRANCH (#20825). A pull request used to be analysed under
# `refs/pull/<n>/merge`, so GitHub itself compared it with its base. A dispatched run is analysed under
# `refs/heads/<branch>` and gets no such comparison, so it is made here, explicitly: an alert open on the head
# ref that is not open on the default branch's latest analysis is NEW, and fails the gate with its rule and
# location. Alert numbers are shared across refs, so the set difference is exact. It only runs when a CodeQL
# analysis of the commit under test was verified below: a docs-only change (no analysis, CodeQL never ran) has
# nothing to compare and keeps the default-branch count, and the wait loop only ever waits on a check run that
# exists, so that path neither hangs nor fails.
DEFAULT_ALERT_REF="refs/heads/${DEFAULT_BRANCH:-main}"
compare_to_default=0
if [ -n "$ALERT_REF" ]; then
  # FAIL CLOSED ON AN UNSCANNED REF. An empty alert list is returned both for
  # "scanned, nothing found" and for "never scanned", and this script exists
  # because those must not share a green tick. So the analysis must be shown to
  # EXIST before a 0 from that ref is believed.
  # #18123: read as a function, because the read may have to be repeated while CodeQL runs.
  read_analyses() {
    analyses_json=$(retry_gh api "repos/${REPO}/code-scanning/analyses?ref=${ALERT_REF}&per_page=100") \
      || fail "could not read code-scanning analyses for ${ALERT_REF} (token scope, or the API errored)"
    # "An analysis exists for this ref" was NOT enough, and that was a fail-open in
    # the first version of this scoping. A pull request ref keeps its analyses when
    # a new commit lands, so a STALE scan of the previous commit satisfied it; and
    # any other tool uploading SARIF to the same ref satisfied it too. Both let the
    # gate count alerts that do not describe the commit under test.
    #
    # So the analysis must be CodeQL's AND must name the commit being tested.
    # GITHUB_SHA on a `pull_request` run is the merge-ref commit the analysis is
    # recorded against, which is what makes this comparable.
    analyses_count=$(printf '%s' "$analyses_json" | jq -e --arg sha "${GITHUB_SHA:-}" '
      if type != "array" then error("expected an array of analyses")
      elif $sha == "" then [.[] | select(.tool.name == "CodeQL")] | length
      else [.[] | select(.tool.name == "CodeQL" and .commit_sha == $sha)] | length
      end
    ' 2>/dev/null)
    [[ "$analyses_count" =~ ^[0-9]+$ ]] \
      || fail "the analyses API did not return a list for ${ALERT_REF} (an error body, or an empty response)"
    if [ -z "${GITHUB_SHA:-}" ]; then
      printf '[codeql-ceiling] GITHUB_SHA unset — the analysis commit is NOT verified\n'
    fi
    # Analyses present for this ref AT ALL, whatever tool and whatever commit. This is
    # the discriminator for a STALE or FOREIGN analysis (#17303): if anything has
    # uploaded to this ref, scanning happens here, so a missing CodeQL analysis for the
    # commit under test is a scan that did not complete -- never "CodeQL does not run
    # here". Deciding that from check-runs instead broke exactly those two cases
    # (#18105 review), because the stub-visible checks of the CURRENT commit say nothing
    # about an analysis uploaded for an earlier one.
    total_analyses=$(printf '%s' "$analyses_json" | jq -e 'if type != "array" then error("not an array") else length end' 2>/dev/null)
    [[ "$total_analyses" =~ ^[0-9]+$ ]] || total_analyses=0
  }
  read_analyses

  # #18123: WAIT, do not fail, while CodeQL is still running for this commit. Both workflows
  # start on the same event and nothing orders this gate after the upload, so on a busy pool
  # the gate read before the analysis existed and failed a required check that a re-run turned
  # green. While a CodeQL check for this commit is not yet completed, re-read the analyses
  # every CODEQL_POLL_S, for at most CODEQL_WAIT_S (one language takes about 14 min, but #22975 runs the languages
  # serially, each behind a memory lease: _gate-code-quality.yml sets the serial bound).
  # Only "not finished yet" waits: a run that has COMPLETED with no analysis still fails
  # below, and so does a run still going when the wait runs out -- a timeout is not a verdict.
  #
  # Check runs attach to the commit that was PUSHED -- the PR head -- while analyses are recorded
  # against the merge commit GITHUB_SHA names (#18123 review: merge bc3dd1f240 had 0 runs, its
  # head 54). So every check-run read uses CODEQL_CHECK_SHA, which _gate-code-quality.yml sets.
  # The default wait covers a single unqueued run; a serial run sets CODEQL_WAIT_S from the workflow.
  #
  # #22842: CodeQL uploads one analysis PER CATEGORY (/language:actions, /language:python, ...)
  # at different times, so "one analysis exists" does not mean the scan is done. The wait ends
  # only when no CodeQL check is pending, whatever analyses_count already is; counting at the
  # first upload read the previous head's alerts for the categories still running (failing on an
  # alert the new head had fixed, or passing before a new one was uploaded). Once the wait ends
  # the analyses are re-read, so the count covers every category.
  readonly CODEQL_CHECK_SHA="${CODEQL_CHECK_SHA:-${GITHUB_SHA:-${ALERT_REF}}}"
  readonly CODEQL_WAIT_S="${CODEQL_WAIT_S:-2400}" CODEQL_POLL_S="${CODEQL_POLL_S:-30}"
  [[ "$CODEQL_WAIT_S" =~ ^[0-9]+$ ]] || fail "CODEQL_WAIT_S='${CODEQL_WAIT_S}' is not a whole number of seconds"
  [[ "$CODEQL_POLL_S" =~ ^[1-9][0-9]*$ ]] || fail "CODEQL_POLL_S='${CODEQL_POLL_S}' must be a positive whole number of seconds"
  wait_started=$SECONDS
  while true; do
    # Anchored like the count below (#18208): 'codeql' alone also matches ci.yml's `run-codeql`
    # caller job, which is reported as a check run of its own, skipped when no language matched.
    pending=$(python3 "$(dirname "${BASH_SOURCE[0]}")/../scripts/lib/check_run_status.py" pending-named \
      "${REPO}" "${CODEQL_CHECK_SHA}" '^CodeQL$|(^|/ )Analyze \(|(^|/ )Detect changed languages' 2>/dev/null) || pending=""
    [[ "$pending" =~ ^[0-9]+$ ]] \
      || fail "could not determine whether a CodeQL run for ${GITHUB_SHA:-$ALERT_REF} is still in progress (the check-runs API errored) — an undetermined answer is not a pass"
    if [ "$pending" -eq 0 ]; then
      # Read AFTER the checks finished (a check completes only after its upload): a read taken
      # before the first pending call can miss a category that finished in between.
      read_analyses
      break
    fi
    waited=$((SECONDS - wait_started))
    [ "$waited" -lt "$CODEQL_WAIT_S" ] \
      || fail "CodeQL is still running for ${CODEQL_CHECK_SHA} after ${waited}s (${pending} check(s) not completed) — re-run once it finishes; a scan that has not finished is not a verdict (#18123)"
    printf '[codeql-ceiling] CodeQL still running for %s (%s check(s)); waiting %ss (%ss so far)\n' \
      "${CODEQL_CHECK_SHA}" "$pending" "$CODEQL_POLL_S" "$waited"
    sleep "$CODEQL_POLL_S"
    # Not what ends the wait (the read at pending==0 is): it fails the gate early on a broken analyses read.
    read_analyses
  done

  if [ "$analyses_count" -gt 0 ]; then
    alerts_query="${alerts_query}&ref=${ALERT_REF}"
    printf '[codeql-ceiling] counting alerts on %s\n' "$ALERT_REF"
    [ "$ALERT_REF" = "$DEFAULT_ALERT_REF" ] || compare_to_default=1
  elif [ "$total_analyses" -gt 0 ]; then
    fail "no CodeQL analysis names ${GITHUB_SHA:-the ref under test} for ${ALERT_REF}, though ${total_analyses} analysis/analyses exist for that ref — a stale scan of an earlier commit, or another tool's SARIF, is not a scan of this commit (#17303)"
  else
    # #18105: zero analyses has two causes and they need opposite answers.
    #
    # ci.yml's `changes` job computes which CodeQL languages a pull request touches (the
    # three `codeql_*` filters, #18208) and does not call the CodeQL body at all when
    # there are none, so a change touching nothing CodeQL scans -- a
    # dependency bump, a docs edit -- produces no analysis at all. Failing closed there
    # blocks a REQUIRED check on a PR that cannot have grown the backlog, and that is
    # what this gate did to every dependency-only PR once it became ref-scoped: #18105
    # read `no CodeQL analysis for refs/pull/18105/merge` and could never pass.
    #
    # The other cause -- CodeQL ran and produced nothing for the commit under test --
    # is the fail-open this scoping exists to close, and must still fail.
    #
    # They are distinguishable by evidence rather than assumption: ask whether CodeQL
    # reported a check for this commit at all.
    # Two names, because one of them is not ours to keep. GitHub publishes a
    # code-scanning status check literally named "CodeQL" (observed `neutral` on a
    # commit CodeQL analysed), and the CodeQL body publishes "Analyze (<language>)" --
    # as "<caller job> / Analyze (<language>)" since ci.yml calls it as a reusable
    # workflow (#18208). Matching only the first would rest the whole discrimination on
    # a platform-chosen name; matching only the workflow's would miss a run that reported
    # the status check and nothing else. Either means CodeQL ran here.
    #
    # NOT the caller job's own name: when no language matched, ci.yml's `run-codeql` job
    # is SKIPPED and still shows as a (skipped) check run. A pattern loose enough to count
    # it ('codeql' alone) would read "CodeQL did not run" as "CodeQL ran and uploaded
    # nothing", which is the fail-closed answer this branch exists to avoid for
    # dependency-only pull requests (#18105).
    # Every page, via the ONE check-runs helper (#16120): one unpaginated page made a
    # CodeQL run sitting past run 100 read as "did not run" (#19085). The helper
    # also exits nonzero when the API's total_count is not the runs read.
    codeql_checks=$(python3 "$(dirname "${BASH_SOURCE[0]}")/../scripts/lib/check_run_status.py" count-named \
      "${REPO}" "${CODEQL_CHECK_SHA}" '^CodeQL$|(^|/ )Analyze \(' 2>/dev/null) || codeql_checks=""
    if [ -z "$codeql_checks" ] || ! [[ "$codeql_checks" =~ ^[0-9]+$ ]]; then
      fail "could not determine whether CodeQL ran for ${ALERT_REF} (the check-runs API errored) — an undetermined answer is not a pass"
    elif [ "$codeql_checks" -eq 0 ]; then
      printf '[codeql-ceiling] CodeQL did not run for this ref — no CodeQL check was reported for %s\n' "${GITHUB_SHA:-$ALERT_REF}"
      printf '[codeql-ceiling] this change touches nothing CodeQL scans, so the ceiling is enforced against the default branch instead\n'
    else
      fail "CodeQL reported ${codeql_checks} check(s) for ${ALERT_REF} but no analysis names ${GITHUB_SHA:-the ref under test} — the scan did not complete for this commit, so 0 open alerts would be a claim about a different commit"
    fi
  fi
else
  printf '[codeql-ceiling] no ref available — counting the default branch\n'
fi

# --paginate: the API caps a page at 100, and the count is the whole point.
open_json=$(retry_gh api --paginate "$alerts_query") \
  || fail "could not read code-scanning alerts for ${REPO} (token missing the security-events scope, or the API errored)"

# Every page must BE an array before anything is counted. `jq -s 'add | length'`
# returns a number for any JSON: an API error object with nine keys counted as
# nine alerts, which at a ceiling of nine PASSED. A gate that accepts an error
# body as a clean result is the exact failure this script was written to prevent,
# so it was doing it to itself (#17303 review).
count=$(printf '%s' "$open_json" | jq -es '
  if length > 0 and all(.[]; type == "array")
  then map(length) | add
  else error("expected one or more JSON arrays, got something else")
  end
' 2>/dev/null)
[[ "$count" =~ ^[0-9]+$ ]] \
  || fail "the alerts API did not return a list of alerts (an error body, or an empty response)"

printf '[codeql-ceiling] %s open alert(s), ceiling %s\n' "$count" "$ceiling"

# The numbers of the open alerts on a ref. Every page must be an array, as above; an API error is a failure.
alert_numbers() {
  local json
  json=$(retry_gh api --paginate "repos/${REPO}/code-scanning/alerts?state=open&per_page=100&ref=$1") \
    || fail "could not read code-scanning alerts for $1 (token scope, or the API errored)"
  printf '%s' "$json" | jq -s 'if length > 0 and all(.[]; type == "array") then add | map(.number) | sort | .[] else error("expected arrays") end' 2>/dev/null \
    || fail "the alerts API did not return a list of alerts for $1"
}

if [ "$compare_to_default" -eq 1 ]; then
  head_numbers=$(alert_numbers "$ALERT_REF") || exit 1
  base_numbers=$(alert_numbers "$DEFAULT_ALERT_REF") || exit 1
  new_numbers=$(comm -23 <(printf '%s\n' "$head_numbers" | sort) <(printf '%s\n' "$base_numbers" | sort) | grep -E '^[0-9]+$' || true)
  if [ -n "$new_numbers" ]; then
    printf '[codeql-ceiling] FAIL: alert(s) open on %s but not on %s: %s\n' "$ALERT_REF" "$DEFAULT_ALERT_REF" "$(printf '%s' "$new_numbers" | tr '\n' ' ')" >&2
    printf '  This change introduced them. Fix each, or dismiss it with a written reason.\n' >&2
    exit 1
  fi
  printf '[codeql-ceiling] no alert on %s is new against %s\n' "$ALERT_REF" "$DEFAULT_ALERT_REF"
fi

if [ "$count" -gt "$ceiling" ]; then
  printf '%s\n' "" >&2
  printf '[codeql-ceiling] FAIL: the open-alert backlog GREW: %s > %s\n' "$count" "$ceiling" >&2
  printf '%s\n' "" >&2
  printf '  Every alert must end FIXED, or DISMISSED WITH A WRITTEN REASON.\n' >&2
  printf '  A dismissal with no reasoning is not adjudication.\n' >&2
  printf '%s\n' "" >&2
  printf '  gh api "repos/%s/code-scanning/alerts?state=open&per_page=100" \\\n' "$REPO" >&2
  printf '    --jq %s.[]|\\"\\\\(.number) \\\\(.rule.id) \\\\(.most_recent_instance.location.path)\\"%s\n' "'" "'" >&2
  printf '%s\n' "" >&2
  printf '  Then lower the number in %s in the same change.\n' "$CEILING_FILE" >&2
  exit 1
fi

if [ "$count" -lt "$ceiling" ]; then
  printf '[codeql-ceiling] FAIL: %s open alert(s) is BELOW the ceiling of %s.\n' "$count" "$ceiling" >&2
  printf '  Lower it to %s in %s — a ceiling left above the real count re-licenses\n' "$count" "$CEILING_FILE" >&2
  printf '  exactly the alerts that were just adjudicated, which is how the backlog grew before.\n' >&2
  exit 1
fi

printf '[codeql-ceiling] OK\n'
