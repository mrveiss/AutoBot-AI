# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# #23036: the smoke jobs publish no host ports (compose.smoke.yml), so every HTTP probe runs from inside the
# frontend container, whose image carries GNU wget. Sourced by _gate-docker-smoke.yml, co-located-smoke.yml and
# hardened-smoke-test.yml from the repo root; the compose files come from COMPOSE_FILE in the job's env.
# shellcheck shell=bash

# #23391: GNU wget defaults to a 900s read timeout and 20 tries, so one unanswered request blocked a job for hours.
# Per-attempt network timeout in seconds: a healthy probe answers in well under a second.
SMOKE_HTTP_TIMEOUT_S="${SMOKE_HTTP_TIMEOUT_S:-20}"
# Attempts per request: callers already poll or assert, so a retry inside wget only multiplies the hang.
SMOKE_HTTP_TRIES="${SMOKE_HTTP_TRIES:-1}"

# Run a command in the frontend container. stdin is closed so it never eats a caller's loop input.
# #23391: a wget run here always carries the request bounds, so no caller in any workflow can hang on one.
fe() {
  if [ "${1:-}" = wget ]; then
    shift
    set -- wget -T "$SMOKE_HTTP_TIMEOUT_S" --tries="$SMOKE_HTTP_TRIES" "$@"
  fi
  docker compose --env-file docker/.env.docker exec -T autobot-frontend "$@" < /dev/null
}

# Prints "<status>\n<body>" for the wget arguments given; stdin is the request body (a file there, never
# argv). The status is empty when no HTTP response arrived: callers decide whether that is acceptable.
fe_http() {
  docker compose --env-file docker/.env.docker exec -T autobot-frontend sh -c \
    't=$1; n=$2; shift 2; b=$(mktemp); o=$(mktemp); h=$(mktemp); cat >"$b"
     [ -s "$b" ] && set -- --post-file="$b" "$@"
     wget -T "$t" --tries="$n" -S --max-redirect=0 --content-on-error -q -O "$o" "$@" 2>"$h" || true
     sed -n "s/^ *HTTP\/[0-9.]* \([0-9]*\).*/\1/p" "$h" | tail -1
     cat "$o"; rm -f "$b" "$o" "$h"' \
    sh "$SMOKE_HTTP_TIMEOUT_S" "$SMOKE_HTTP_TRIES" "$@"
}

# Prints the Content-Type of a URL, empty when there is none.
fe_ctype() {
  fe sh -c 'wget -T "$2" --tries="$3" -S -q -O /dev/null "$1" 2>&1 | tr -d "\r" \
    | sed -n "s/^ *[Cc]ontent-[Tt]ype: *//p" | tail -1' sh "$1" "$SMOKE_HTTP_TIMEOUT_S" "$SMOKE_HTTP_TRIES"
}

# True when the URL answers 2xx from inside the frontend container.
fe_ok() { fe wget -q -O /dev/null "$1" > /dev/null 2>&1; }
