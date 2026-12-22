#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Watchdog for a GitHub Actions self-hosted runner.
#
# Detects the "ghost busy" condition — runner reports busy=true to GitHub but
# no job is actually running locally — and restarts the service to clear it.
#
# #15309: this must run ON THE HOST THAT ACTUALLY HOSTS THE RUNNER — the
# service restart below is local (`sudo systemctl restart`), so scheduling
# this from any other machine cannot work. RUNNER_NAME and SERVICE_NAME are
# REQUIRED (no default): the original defaults pointed at a runner
# ("MV-Stealth-VM") that was later decommissioned, and the script kept
# "working" — silently targeting nothing — for months. A missing required
# value now fails loudly instead of quietly matching the wrong runner.
#
# Install as a systemd instance timer, one instance per runner, using the
# tracked templates in scripts/systemd/ (see docs/developer/RUNNER_WATCHDOG.md for
# the full install sequence and the per-runner inventory):
#   scripts/systemd/runner-watchdog@.service
#   scripts/systemd/runner-watchdog@.timer
#
# Prerequisites:
#   - GH_TOKEN env var with repo scope (or set GITHUB_TOKEN)
#   - RUNNER_NAME and SERVICE_NAME env vars, set to THIS host's own runner
#   - jq installed
#   - systemd service named actions.runner.<owner>-<repo>.<runner>.service
#   - sudo passwordless for: systemctl restart <service>
#   - a log path the invoking (non-root) user can write — NOT /var/log,
#     which is root:syslog on these hosts and silently drops the redirect
#     before the script ever runs (#15309 fault #1)

set -euo pipefail

REPO="${REPO:-mrveiss/AutoBot-AI}"
TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
LOG_PREFIX="[runner-watchdog $(date -u +%Y-%m-%dT%H:%M:%SZ)]"

if [[ -z "${RUNNER_NAME:-}" ]]; then
  echo "$LOG_PREFIX ERROR: RUNNER_NAME not set. This must be THIS host's own runner name" \
    "(gh api repos/${REPO}/actions/runners) — no default, so a stale or wrong value" \
    "cannot silently target a decommissioned runner (#15309)." >&2
  exit 1
fi

if [[ -z "${SERVICE_NAME:-}" ]]; then
  echo "$LOG_PREFIX ERROR: SERVICE_NAME not set. Expected" \
    "actions.runner.<owner>-<repo-with-dashes>.${RUNNER_NAME}.service for THIS host's runner." >&2
  exit 1
fi

if [[ -z "$TOKEN" ]]; then
  echo "$LOG_PREFIX ERROR: GH_TOKEN or GITHUB_TOKEN not set; cannot query runner state" >&2
  exit 1
fi

# Compare the live runner list with the tracked inventory (#23075). The inventory listed
# two retired runners while ten were live and nothing noticed. CI cannot do this: the
# workflow token cannot list self-hosted runners, so the check lives where a token can.
INVENTORY="${RUNNER_INVENTORY:-$(dirname "$0")/runner-watchdog-inventory.yaml}"

# A `name:` key anywhere in an entry (not only first), with or without quotes or a trailing comment: all of them
# are the same value under the YAML loader the schedule check uses (#23538 review). jq is the host's only
# declared tool, so there is no YAML parser here; the comment and quote strip is what yaml.safe_load agrees on.
inventory_names() {
  sed -n -E 's/^[[:space:]]*(-[[:space:]]+)?name:[[:space:]]*//p' "$INVENTORY" \
    | sed -E 's/[[:space:]]+#.*$//; s/[[:space:]]*$//' | tr -d "\"'" | sort -u
}

# Print every name present on only one side; return non-zero when any exists.
report_divergence() {
  local live="$1" listed only_live only_listed
  listed="$(inventory_names)"
  if [[ -z "$listed" ]]; then
    echo "$LOG_PREFIX DIVERGENCE: no runner names read from $INVENTORY" >&2
    return 1
  fi
  live="$(echo "$live" | jq -r '.runners[].name' | sort -u)"
  only_live="$(comm -23 <(echo "$live") <(echo "$listed"))"
  only_listed="$(comm -13 <(echo "$live") <(echo "$listed"))"
  [[ -z "$only_live" && -z "$only_listed" ]] && return 0
  [[ -n "$only_live" ]] &&
    echo "$LOG_PREFIX DIVERGENCE: live runner(s) missing from the inventory: $(paste -sd' ' <<<"$only_live")" >&2
  [[ -n "$only_listed" ]] &&
    echo "$LOG_PREFIX DIVERGENCE: inventory runner(s) not registered: $(paste -sd' ' <<<"$only_listed")" >&2
  return 1
}

# Fetch runner state from GitHub: every page, since the API returns one page at a time and a runner past the
# first would otherwise read as "not registered". A short page is the last one.
RUNNER_PAGE_SIZE=100
fetch_runners() {
  local page=1 body count all='{"runners":[]}'
  while :; do
    body=$(curl -fsSL \
      -H "Authorization: Bearer $TOKEN" \
      -H "Accept: application/vnd.github+json" \
      "https://api.github.com/repos/${REPO}/actions/runners?per_page=${RUNNER_PAGE_SIZE}&page=${page}")
    all=$(jq -n --argjson a "$all" --argjson b "$body" '{runners: ($a.runners + $b.runners)}')
    count=$(echo "$body" | jq '.runners | length')
    [[ "$count" -lt "$RUNNER_PAGE_SIZE" ]] && break
    page=$((page + 1))
  done
  echo "$all"
}
RUNNER_JSON=$(fetch_runners)

# How many Runner.Worker processes run locally. pgrep -c prints the count (0 included) and exits 1 when nothing
# matched, which is a valid answer, not a failure; only an exit above 1 (bad option, no process table) means the
# count is unknown, and a restart must not follow from an unknown count (#23538 review).
count_worker_processes() {
  local count rc=0
  count=$(pgrep -c -f "Runner.Worker" 2>/dev/null) || rc=$?
  if [[ "$rc" -gt 1 ]]; then
    echo "$LOG_PREFIX ERROR: pgrep failed (exit $rc); the worker count is unknown, not restarting." >&2
    return 1
  fi
  echo "${count:-0}"
}

DIVERGED=0
report_divergence "$RUNNER_JSON" || DIVERGED=1

BUSY=$(echo "$RUNNER_JSON" | jq -r --arg name "$RUNNER_NAME" \
  '.runners[] | select(.name==$name) | .busy')
RUNNER_STATUS=$(echo "$RUNNER_JSON" | jq -r --arg name "$RUNNER_NAME" \
  '.runners[] | select(.name==$name) | .status')

if [[ -z "$BUSY" || -z "$RUNNER_STATUS" ]]; then
  echo "$LOG_PREFIX ERROR: runner '$RUNNER_NAME' not found in API response" >&2
  exit 1
fi

echo "$LOG_PREFIX runner=$RUNNER_NAME status=$RUNNER_STATUS busy=$BUSY"

if [[ "$BUSY" == "true" ]]; then
  # Check whether a job process is actually running locally
  RUNNER_PID_COUNT=$(count_worker_processes) || exit 1
  if [[ "$RUNNER_PID_COUNT" -eq 0 ]]; then
    echo "$LOG_PREFIX GHOST BUSY detected (busy=true, no Runner.Worker process). Restarting service."
    sudo systemctl restart "$SERVICE_NAME"
    echo "$LOG_PREFIX Service restarted."
  else
    echo "$LOG_PREFIX Runner is genuinely busy ($RUNNER_PID_COUNT worker process(es)). No action."
  fi
else
  echo "$LOG_PREFIX Runner is healthy (busy=false). No action."
fi

# A divergence is reported after the ghost-busy handling so it never blocks a restart, and
# fails the unit so it shows up in systemd (#23075).
exit "$DIVERGED"
