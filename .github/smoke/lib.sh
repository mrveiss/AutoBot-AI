# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# #23036: the smoke jobs publish no host ports (compose.smoke.yml), so every HTTP probe runs from inside the
# frontend container, whose image carries GNU wget. Sourced by _gate-docker-smoke.yml, co-located-smoke.yml and
# hardened-smoke-test.yml from the repo root; the compose files come from COMPOSE_FILE in the job's env.
# shellcheck shell=bash

# Run a command in the frontend container. stdin is closed so it never eats a caller's loop input.
fe() { docker compose --env-file docker/.env.docker exec -T autobot-frontend "$@" < /dev/null; }

# Prints "<status>\n<body>" for the wget arguments given; stdin is the request body (a file there, never
# argv). The status is empty when no HTTP response arrived: callers decide whether that is acceptable.
fe_http() {
  docker compose --env-file docker/.env.docker exec -T autobot-frontend sh -c \
    'b=$(mktemp); o=$(mktemp); h=$(mktemp); cat >"$b"
     [ -s "$b" ] && set -- --post-file="$b" "$@"
     wget -S --max-redirect=0 --content-on-error -q -O "$o" "$@" 2>"$h" || true
     sed -n "s/^ *HTTP\/[0-9.]* \([0-9]*\).*/\1/p" "$h" | tail -1
     cat "$o"; rm -f "$b" "$o" "$h"' sh "$@"
}

# Prints the Content-Type of a URL, empty when there is none.
fe_ctype() {
  fe sh -c 'wget -S -q -O /dev/null "$1" 2>&1 | tr -d "\r" | sed -n "s/^ *[Cc]ontent-[Tt]ype: *//p" | tail -1' sh "$1"
}

# True when the URL answers 2xx from inside the frontend container.
fe_ok() { fe wget -q -O /dev/null "$1" > /dev/null 2>&1; }
