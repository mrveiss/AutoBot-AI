#!/bin/sh
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The one way the scripts and playbooks take a Redis dump (#24401, #24395).
#
#   redis_dump.sh [options] --out=FILE  take a new snapshot into FILE
#   redis_dump.sh [options] --out=-     take a new snapshot and write it to stdout
#   redis_dump.sh [options] COMMAND...  ask Redis something, with the same credential
#
#   options: --host= --port= --env-file= --timeout=SECONDS; an empty value keeps the default.
#
# It runs where redis-cli is: as a playbook's script, over ssh (`sh -s -- ... < redis_dump.sh`), or in a container
# (`sh -c "$(cat redis_dump.sh)" redis_dump ...`, which leaves stdin for --env-file=/dev/stdin).
#
# `redis-cli --rdb` has Redis make a snapshot for this call and hands it over, and ends with an error when it does not
# get all of it. No file of Redis is read, so neither its name nor its directory matters. A `BGSAVE` with a pause after
# it would only start a save, and the file copied then can be an older one.
#
# The credential comes from REDISCLI_AUTH, or from the file of the nightly backup (roles/redis, #17932). It is never an
# argument and never printed. FILE appears only once the snapshot is complete, readable by its owner only, and a file
# that is already there is refused and not replaced.
set -eu
umask 077

die() {
    echo "failed: $*" >&2
    exit 1
}

out="" host="" port="" limit=300
env_file=/etc/autobot/redis-backup.env
while [ $# -gt 0 ]; do
    case $1 in
        --out=*) out=${1#--out=} ;;
        --host=*) host=${1#--host=} ;;
        --port=*) port=${1#--port=} ;;
        --env-file=*) [ -z "${1#--env-file=}" ] || env_file=${1#--env-file=} ;;
        --timeout=*) [ -z "${1#--timeout=}" ] || limit=${1#--timeout=} ;;
        --*) die "unknown option $1" ;;
        *) break ;;
    esac
    shift
done
if [ -n "$out" ] && [ $# -gt 0 ]; then die "--out takes no Redis command"; fi
if [ -z "$out" ] && [ $# -eq 0 ]; then die "neither --out nor a Redis command"; fi
command -v redis-cli >/dev/null 2>&1 || die "redis-cli is not installed here"

# Parsed, never sourced. The file is root's alone; sudo -n reads it for a user that may, and asks nothing.
settings="" note="" user="${REDIS_USERNAME:-}"
if [ -z "${REDISCLI_AUTH:-}" ]; then
    unset REDISCLI_AUTH
    if [ -r "$env_file" ]; then
        settings=$(cat "$env_file")
    elif [ -e "$env_file" ]; then
        settings=$(sudo -n cat "$env_file" </dev/null 2>/dev/null) || note="; the credential file $env_file can't be read"
    fi
    password=$(printf '%s\n' "$settings" | sed -n 's/^REDISCLI_AUTH=//p' | head -n 1)
    if [ -n "$password" ]; then
        export REDISCLI_AUTH="$password"
        user=$(printf '%s\n' "$settings" | sed -n 's/^REDIS_USERNAME=//p' | head -n 1)
    fi
else
    export REDISCLI_AUTH
fi

# shellcheck disable=SC2086 # two words when a user is set, none when not
set -- ${user:+--user "$user"} "$@"
[ -z "$port" ] || set -- -p "$port" "$@"
[ -z "$host" ] || set -- -h "$host" "$@"

if [ -z "$out" ]; then
    # --raw: on a terminal, which Ansible's `script` has, redis-cli would format the reply.
    exec timeout "$limit" redis-cli --raw "$@" </dev/null
fi

# A signal ends the save and then the script through its exit, which removes the unfinished copy.
save=
# shellcheck disable=SC2329,SC2317 # called from the traps
stop() {
    [ -z "$save" ] || kill "$save" 2>/dev/null || true
    exit "$1"
}
trap 'stop 129' HUP
trap 'stop 130' INT
trap 'stop 143' TERM

if [ "$out" = "-" ]; then
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    part="$work/dump.rdb"
else
    [ ! -e "$out" ] || die "$out exists already; it is not replaced"
    part=$(mktemp "$out.partial.XXXXXX")
    trap 'rm -f "$part"' EXIT
fi

status=0
timeout "$limit" redis-cli "$@" --rdb "$part" </dev/null >&2 &
save=$! # in the background and waited for, as sh answers no signal while a program runs in front
wait "$save" || status=$?
save=
case $status in
    0) ;;
    124 | 143) die "Redis did not hand over a snapshot within $limit seconds" ;;
    *) die "Redis did not hand over a snapshot (redis-cli ended with $status)$note" ;;
esac
[ "$(head -c 5 "$part" 2>/dev/null)" = "REDIS" ] || die "what Redis sent is not a snapshot$note"

if [ "$out" = "-" ]; then
    cat "$part"
else
    [ ! -e "$out" ] || die "$out appeared meanwhile; it is not replaced"
    mv "$part" "$out"
fi
