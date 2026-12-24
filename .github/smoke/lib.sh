# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# #23036: the smoke jobs publish no host ports (compose.smoke.yml), so every HTTP probe runs from inside the
# frontend container, whose image carries GNU wget; the one exception is ws_upgrade_status (#23479). Sourced by
# _gate-docker-smoke.yml, co-located-smoke.yml and hardened-smoke-test.yml from the repo root; the compose files
# come from COMPOSE_FILE in the job's env.
# shellcheck shell=bash

# #23391: GNU wget defaults to a 900s read timeout and 20 tries, so one unanswered request blocked a job for hours.
# Per-attempt network timeout in seconds: a healthy probe answers in well under a second.
SMOKE_HTTP_TIMEOUT_S="${SMOKE_HTTP_TIMEOUT_S:-20}"
# Attempts per request: callers already poll or assert, so a retry inside wget only multiplies the hang.
SMOKE_HTTP_TRIES="${SMOKE_HTTP_TRIES:-1}"

# #23391: wget's bounds cannot end a `docker compose exec` session that never returns, so every docker call that
# runs or waits inside a container is bounded from outside too. Keep it above wget's per-attempt timeout.
SMOKE_EXEC_TIMEOUT_S="${SMOKE_EXEC_TIMEOUT_S:-60}"
# Grace between TERM and KILL for a command that ignores the first signal.
SMOKE_EXEC_KILL_AFTER_S="${SMOKE_EXEC_KILL_AFTER_S:-10}"
# The step's own stderr, saved now: progress and hang messages must survive a caller's `>/dev/null 2>&1`.
exec {SMOKE_LOG_FD}>&2

# bounded <what> <command...>: prints a progress line, runs the command for at most SMOKE_EXEC_TIMEOUT_S, and
# names <what> when it expires. <what> goes to the log as is, so it must never carry a credential. No
# `--foreground`: the whole process group must die, or the compose plugin outlives the docker CLI.
bounded() {
  local what="$1" rc=0
  shift
  echo "smoke: $what" >&"$SMOKE_LOG_FD"
  timeout --kill-after="$SMOKE_EXEC_KILL_AFTER_S" "$SMOKE_EXEC_TIMEOUT_S" "$@" || rc=$?
  # 124 is the expiry; 137 is a command that needed the KILL
  if [ "$rc" = 124 ] || [ "$rc" = 137 ]; then
    echo "::error::'$what' did not return within ${SMOKE_EXEC_TIMEOUT_S}s (exit $rc)" >&"$SMOKE_LOG_FD"
  fi
  return "$rc"
}

# compose_exec <service> <command...>: the one bounded `docker compose exec`; stdin is passed through. The log
# names the service, the program and the URL only, never a header or a script; SMOKE_WHAT overrides the program.
compose_exec() {
  local svc="$1" url="" arg
  shift
  for arg in "$@"; do
    case "$arg" in http://* | https://*) url=" $arg" ;; esac
  done
  bounded "docker compose exec $svc: ${SMOKE_WHAT:-$1}$url" \
    docker compose --env-file docker/.env.docker exec -T "$svc" "$@"
}

# Run a command in the frontend container. stdin is closed so it never eats a caller's loop input.
# #23391: a wget run here always carries the request bounds, so no caller in any workflow can hang on one.
fe() {
  if [ "${1:-}" = wget ]; then
    shift
    set -- wget -T "$SMOKE_HTTP_TIMEOUT_S" --tries="$SMOKE_HTTP_TRIES" "$@"
  fi
  compose_exec autobot-frontend "$@" < /dev/null
}

# Prints "<status>\n<body>" for the wget arguments given; stdin is the request body (a file there, never
# argv). The status is empty when no HTTP response arrived: callers decide whether that is acceptable.
fe_http() {
  SMOKE_WHAT="wget" compose_exec autobot-frontend sh -c \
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

# #23479: the WebSocket upgrade status of a frontend path, e.g. 101; 000 when no HTTP response arrived. Through
# `fe_http` the wget probe yielded no status line for the 101, only the close frame. curl's %{http_code} reads it
# (run 48620517506 did, from the host), and the SLM image carries curl (its
# compose healthcheck runs curl), so the probe runs there and reaches the frontend nginx over the compose network
# (`server_name _`), with no host port published. The SLM auth-closes the socket (4001), so curl returns at once.
ws_upgrade_status() {
  compose_exec autobot-slm curl -s -o /dev/null -w '%{http_code}' \
    --max-time "$SMOKE_HTTP_TIMEOUT_S" -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
    -H 'Sec-WebSocket-Version: 13' -H "Sec-WebSocket-Key: $(openssl rand -base64 16)" \
    "http://autobot-frontend$1" < /dev/null || true
}
