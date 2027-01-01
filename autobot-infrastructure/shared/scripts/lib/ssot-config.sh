#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Shell-side Single Source of Truth reader (#14041).
#
# 56 scripts under autobot-infrastructure/ have always done:
#
#     source "$SCRIPT_DIR/lib/ssot-config.sh" 2>/dev/null || true
#
# and this file has never existed, so every ${VAR:-literal} in those scripts has
# always silently taken its hardcoded fallback. This file is what they were always
# meant to source. It mirrors autobot_shared/ssot_config.py's Pydantic field
# defaults (the canonical SSOT the Python side reads) rather than inventing a
# second source of truth: same .env file, same default values, only exported as
# plain shell variables instead of typed Pydantic fields.
#
# Scope note (#14041 enumeration, docs/audit/ssot_config_shell_library_14041.md):
# this file exports exactly the variables the 56 scripts were proven to consume.
#
# #14173 follow-up: AUTOBOT_SSH_KEY, AUTOBOT_SSH_USER, AUTOBOT_SLM_NODE_ID and
# the four AUTOBOT_VNC_* names below were left out of the original #14041 pass
# because none of them had a canonical value anywhere at the time. They now do
# (autobot_shared/ssot_config.py PathConfig.management_ssh_key_path/ssh_user,
# MiscConfig.slm_node_id, PortConfig.vnc_server) -- see section 3b below.
#
# Source this file -- do not execute it.

# Idempotent: several of the 56 callers are sourced by other scripts in this set
# (e.g. utilities/check-time-sync.sh sourcing this indirectly through a shared
# helper), so a second `source` must be a fast no-op rather than re-running the
# .env load and re-declaring VMS.
if [ -n "${_AUTOBOT_SSOT_CONFIG_LOADED:-}" ]; then
    return 0 2>/dev/null || exit 0
fi
_AUTOBOT_SSOT_CONFIG_LOADED=1

# ---------------------------------------------------------------------------
# 1. Resolve PROJECT_ROOT the same way every other shell consumer does (#13149).
#    Prefer the canonical resolver (scripts/lib/project_root.sh) over
#    reimplementing the walk-up-for-.env logic a second time; fall back to a
#    minimal inline walk if the checkout layout doesn't have it (e.g. a
#    deployed install that only ships autobot-infrastructure/).
# ---------------------------------------------------------------------------
if [ -z "${PROJECT_ROOT:-}" ]; then
    _ssot_lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
    _ssot_resolver="${_ssot_lib_dir}/../../../../scripts/lib/project_root.sh"
    if [ -n "${_ssot_lib_dir}" ] && [ -f "${_ssot_resolver}" ]; then
        # shellcheck source=/dev/null
        source "${_ssot_resolver}"
    else
        _ssot_walk="${_ssot_lib_dir:-.}"
        while [ -n "${_ssot_walk}" ] && [ "${_ssot_walk}" != "/" ] && [ ! -e "${_ssot_walk}/.env" ]; do
            _ssot_walk="$(dirname "${_ssot_walk}")"
        done
        PROJECT_ROOT="${_ssot_walk:-${AUTOBOT_BASE_DIR:-/opt/autobot}}"
        unset _ssot_walk
    fi
    unset _ssot_lib_dir _ssot_resolver
fi
export PROJECT_ROOT

# What autobot_ollama_url (section 5) asks about: the address variables in this shell's ENVIRONMENT,
# quoted as the .env reader reads them. Noted here, before .env overwrites what the caller set, and put
# back after it: a process this shell starts must dial the address the script checked (#23916).
_AUTOBOT_OLLAMA_ENV_FILE="${PROJECT_ROOT}/.env"
_autobot_note_ollama_environment() {
    local _ssot_name _ssot_value
    _AUTOBOT_OLLAMA_CALLER=""
    _AUTOBOT_OLLAMA_RESTORE=()
    for _ssot_name in AUTOBOT_OLLAMA_ENDPOINT AUTOBOT_OLLAMA_URL AUTOBOT_OLLAMA_HOST AUTOBOT_OLLAMA_PORT OLLAMA_URL OLLAMA_HOST; do
        [ -n "${!_ssot_name+x}" ] && [[ "${!_ssot_name@a}" == *x* ]] || continue
        # A caller's blank is not set: .env answers. A loaded file's blank (ssot_load_env_files) reaches a child.
        [ -n "${!_ssot_name}" ] || [ "${1:-}" != caller ] || continue
        _AUTOBOT_OLLAMA_RESTORE+=("${_ssot_name}=${!_ssot_name}")
        _ssot_value=${!_ssot_name//\\/\\\\}
        _AUTOBOT_OLLAMA_CALLER+="${_ssot_name}='${_ssot_value//\'/\\\'}'"$'\n'
    done
}
_autobot_note_ollama_environment caller

# ---------------------------------------------------------------------------
# 2. Load the master .env -- the exact file autobot_shared/ssot_config.py reads
#    (env_file=PROJECT_ROOT/.env). Same mechanism used by the pre-existing
#    "lib not found" fallback block in check_status.sh and friends: `set -a`
#    around a plain source, so every KEY=VALUE line becomes an exported var.
#    A missing .env (dev checkout with no deployment configured) is normal --
#    the defaults below cover that case.
#
#    Guarded, not bare: an ordinary authoring mistake in .env (an unescaped
#    $(...) or backtick) executes as a command substitution and can fail. A
#    bare `source` here would propagate that failure to a `set -e` caller and
#    kill it with NO output (stderr was being discarded) -- the worst outcome
#    for something like vm-management/status-all-vms.sh, a health-check
#    script. `if ! source ...` catches the failure so `set -e` never sees an
#    uncaught error, and a message goes to stderr either way.
# ---------------------------------------------------------------------------
if [ -f "${PROJECT_ROOT}/.env" ]; then
    set -a
    # shellcheck source=/dev/null
    if ! source "${PROJECT_ROOT}/.env"; then
        echo "ssot-config.sh: WARNING: ${PROJECT_ROOT}/.env did not source cleanly (see the error above this line) -- continuing with whatever it set before failing, plus SSOT defaults for the rest" >&2
    fi
    set +a
fi
# As in the backend, a variable the caller set outranks .env.
[ "${#_AUTOBOT_OLLAMA_RESTORE[@]}" -eq 0 ] || export "${_AUTOBOT_OLLAMA_RESTORE[@]}"

# ---------------------------------------------------------------------------
# 3. Defaults -- one per variable the #14041 enumeration proved is consumed by
#    the 56 scripts AND has a canonical value. Values match
#    autobot_shared/ssot_config.py field-for-field:
#      VMConfig, PortConfig, RedisConfig (autobot_shared/ssot_config.py).
#    `:=` only assigns when the variable is unset or empty, so a value already
#    exported by .env above (or by the calling script/environment) always wins.
# ---------------------------------------------------------------------------

# A value no port can be is dropped with a message, so the default below applies, as in
# PortNumberSettings (#15576). The browser guard's two ports also take 0, "no external proxy".
_autobot_drop_impossible_ports() {
    local _ssot_name _ssot_lowest
    for _ssot_name in "${!AUTOBOT_@}"; do
        case "${_ssot_name}" in
            AUTOBOT_BROWSER_GUARD_PUBLIC_PORT | AUTOBOT_BROWSER_GUARD_INTERNAL_PORT) _ssot_lowest=0 ;;
            *_PORT) _ssot_lowest=1 ;;
            *) continue ;;
        esac
        [ -n "${!_ssot_name}" ] || continue
        if [[ "${!_ssot_name}" =~ ^[[:space:]]*0*([0-9]{1,5})[[:space:]]*$ ]] &&
            (( 10#${BASH_REMATCH[1]} >= _ssot_lowest && 10#${BASH_REMATCH[1]} <= 65535 )); then
            continue
        fi
        echo "ssot-config.sh: ${_ssot_name} is not a port (${_ssot_lowest}-65535); using the default" >&2
        unset "${_ssot_name}"
    done
}
_autobot_drop_impossible_ports

# The Ollama pair is exported only when the caller or .env set it (#18357): a child process would
# read an exported default as a chosen host, above OLLAMA_URL and OLLAMA_HOST. A blank is not set.
[ -n "${AUTOBOT_OLLAMA_HOST:-}" ] || unset AUTOBOT_OLLAMA_HOST
[ -n "${AUTOBOT_OLLAMA_PORT:-}" ] || unset AUTOBOT_OLLAMA_PORT

# VMConfig -- Issue #2953: 127.0.0.1 for single-host installs, overridden by
# .env AUTOBOT_*_HOST on distributed installs.
: "${AUTOBOT_BACKEND_HOST:=127.0.0.1}"
: "${AUTOBOT_FRONTEND_HOST:=127.0.0.1}"
: "${AUTOBOT_NPU_WORKER_HOST:=127.0.0.1}"
: "${AUTOBOT_REDIS_HOST:=127.0.0.1}"
: "${AUTOBOT_AI_STACK_HOST:=127.0.0.1}"
: "${AUTOBOT_BROWSER_SERVICE_HOST:=127.0.0.1}"
: "${AUTOBOT_SLM_HOST:=127.0.0.1}"
: "${AUTOBOT_OLLAMA_HOST:=127.0.0.1}"
: "${AUTOBOT_CHROMADB_HOST:=127.0.0.1}"

# PortConfig
: "${AUTOBOT_BACKEND_PORT:=8001}"
: "${AUTOBOT_BACKEND_TLS_PORT:=8443}"  # the backend behind nginx, over HTTPS (TLSConfig)
: "${AUTOBOT_FRONTEND_PORT:=5173}"  # Vite dev server only (#19326)
: "${AUTOBOT_FRONTEND_HTTP_PORT:=80}"  # nginx HTTP; AUTOBOT_FRONTEND_SERVED_BY has no default (vite|nginx)
: "${AUTOBOT_FRONTEND_TLS_PORT:=443}"  # nginx HTTPS
: "${AUTOBOT_NPU_WORKER_PORT:=8081}"
# PortConfig.npu_windows -- the Windows NPU worker, a separate service on 8082 (#19325)
: "${AUTOBOT_NPU_WORKER_WINDOWS_PORT:=8082}"
: "${AUTOBOT_REDIS_PORT:=6379}"
: "${AUTOBOT_AI_STACK_PORT:=8080}"
# Issue #4052: 9001 is the browser service; 3000 is Grafana. Several of the 56
# scripts hardcoded 3000 for this port before this file existed -- see the
# divergence table in docs/audit/ssot_config_shell_library_14041.md.
: "${AUTOBOT_BROWSER_SERVICE_PORT:=9001}"
: "${AUTOBOT_OLLAMA_PORT:=11434}"
: "${AUTOBOT_VNC_PORT:=6080}"
: "${AUTOBOT_GRAFANA_PORT:=3000}"  # the monitoring Grafana, not the logging stack's own (#23899)
# #19321: the port ChromaDB listens on (PortConfig.chromadb). Pinned to the SSOT
# default by repo_tests/chromadb_port_one_home_19321_test.py.
: "${AUTOBOT_CHROMADB_PORT:=8100}"

# RedisConfig
: "${AUTOBOT_REDIS_PASSWORD:=}"

# Redis database numbers: never a literal here (#19232). redis-databases.yaml is the
# one table (autobot_shared/redis_management/types.py reads the same file), and an
# AUTOBOT_REDIS_DB_<NAME> already in the environment wins, as it does in Python.
_AUTOBOT_REDIS_DATABASES_YAML="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../config" 2>/dev/null && pwd)/redis-databases.yaml"
if [ ! -f "${_AUTOBOT_REDIS_DATABASES_YAML}" ]; then
    _AUTOBOT_REDIS_DATABASES_YAML="${PROJECT_ROOT}/autobot-infrastructure/shared/config/redis-databases.yaml"
fi

# _autobot_redis_yaml_table -- "name number" for every database redis-databases.yaml declares; the whole
# value, not its first word: "0 invalid" must be refused, 0 is the main data (#19751). An entry this
# reader cannot read is printed too, as "inline" (written on one line) or "missing" (no db line) (#24268).
_autobot_redis_yaml_table() {
    awk '
        function unread() { if (name != "") print name, "missing"; name = "" }
        /^redis_databases:/ { inside = 1; next }
        inside && /^[^ #]/ { exit }
        inside && /^  [^ #][^:]*:/ {
            unread()
            name = $0; sub(/^  /, "", name); sub(/:.*$/, "", name)
            rest = $0; sub(/^[^:]*:[ \t]*/, "", rest)
            if (rest != "" && rest !~ /^#/) { print name, "inline"; name = "" }
            next
        }
        inside && name != "" && /^    db:/ {
            value = $0; sub(/^    db:[ \t]*/, "", value); sub(/[ \t]+#.*$/, "", value)
            print name, value; name = ""
        }
        END { unread() }
    ' "${_AUTOBOT_REDIS_DATABASES_YAML}" 2>/dev/null
}

# _autobot_redis_override NAME -- the raw AUTOBOT_REDIS_DB_<NAME> value; workflows also
# answers to the legacy AUTOBOT_REDIS_DB_TASKS (database_overrides.LEGACY_ENV_NAMES).
# A blank or whitespace-only value is no request, as in database_overrides._requested.
_autobot_redis_override() {
    [[ "$1" =~ ^[A-Za-z0-9_]+$ ]] || return 0 # no variable can be named after any other key
    local var="AUTOBOT_REDIS_DB_${1^^}"
    if [[ "${!var:-}" =~ [^[:space:]] ]]; then
        echo "${var}=${!var}"
    elif [ "$1" = "workflows" ] && [[ "${AUTOBOT_REDIS_DB_TASKS:-}" =~ [^[:space:]] ]]; then
        echo "AUTOBOT_REDIS_DB_TASKS=${AUTOBOT_REDIS_DB_TASKS}"
    fi
}

# Highest Redis index, as database_overrides.MAX_DATABASE_INDEX (pinned equal by a test).
_AUTOBOT_REDIS_MAX_DB=15

# _autobot_redis_number VALUE -- VALUE trimmed, if it is ASCII digits within 0.._AUTOBOT_REDIS_MAX_DB.
_autobot_redis_number() {
    local v="$1"
    v="${v#"${v%%[![:space:]]*}"}"
    v="${v%"${v##*[![:space:]]}"}"
    [[ "$v" =~ ^[0-9]+$ ]] || return
    local d="${v#"${v%%[!0]*}"}" # leading zeros stripped, as int() does
    # Bound the digit count before any arithmetic: bash wraps at 2^64, int() does not.
    (( ${#d} <= 2 )) && (( 10#${d:-0} <= _AUTOBOT_REDIS_MAX_DB )) && echo $((10#${d:-0}))
}

# _autobot_redis_no_override NAME... -- non-zero and a message when an override is set for any NAME.
_autobot_redis_no_override() {
    local name entry
    for name in "$@"; do
        entry="$(_autobot_redis_override "$name")"
        [ -z "${entry}" ] && continue
        echo "ssot-config.sh: refused ${entry}: redis-databases.yaml declares a database number this shell cannot read, so no override can be checked. Write every db as a plain number (0-${_AUTOBOT_REDIS_MAX_DB})" >&2
        return 1
    done
}

# autobot_redis_db NAME -- print NAME's database number; non-zero and a message if unknown.
# Same rules as autobot_shared/redis_management/database_overrides.py: an override that is
# not a non-negative integer, or that lands two databases on one number, is refused -- said
# on stderr -- and that database keeps its YAML number. With any override set and a declared number
# this shell cannot read, no number is given (#24268).
autobot_redis_db() {
    local -A yaml=() accepted=() source=() final=()
    local name number entry other parsed changed=1
    local -a unreadable=()
    # A declared number obeys the override rule too (database_overrides.declared_number, #19751).
    # 010 is refused: YAML reads it as 8, this shell as 10, and each would open another database.
    while read -r name number; do
        if [[ ! "${name}" =~ ^[A-Za-z0-9_]+$ ]]; then
            unreadable+=("$name") # a key no override can name: the whole entry is unreadable (#24268)
        elif [[ "${number}" != 0[0-9]* ]] && parsed="$(_autobot_redis_number "${number}")"; then
            yaml[$name]=$parsed
        elif [ "$name" = "$1" ]; then
            echo "ssot-config.sh: redis-databases.yaml: '$1' declares db '${number}', which is not a Redis database number (0-${_AUTOBOT_REDIS_MAX_DB})" >&2
            return 1
        else
            unreadable+=("$name")
        fi
    done < <(_autobot_redis_yaml_table)
    if [ -z "${yaml[$1]:-}" ]; then
        echo "ssot-config.sh: no Redis database '$1' in ${_AUTOBOT_REDIS_DATABASES_YAML}" >&2
        return 1
    fi
    [ "${#unreadable[@]}" -eq 0 ] || _autobot_redis_no_override "${!yaml[@]}" "${unreadable[@]}" || return 1
    for name in "${!yaml[@]}"; do
        entry="$(_autobot_redis_override "$name")"
        [ -z "${entry}" ] && continue
        source[$name]="${entry}"
        if parsed="$(_autobot_redis_number "${entry#*=}")"; then
            accepted[$name]=$parsed
        elif [ "$name" = "$1" ]; then
            echo "ssot-config.sh: refused ${entry}: not a Redis database number (0-${_AUTOBOT_REDIS_MAX_DB}) (keeping redis-databases.yaml)" >&2
        fi
    done
    while [ "${changed}" = 1 ]; do
        changed=0
        for name in "${!yaml[@]}"; do final[$name]="${accepted[$name]:-${yaml[$name]}}"; done
        for name in "${!accepted[@]}"; do
            for other in "${!final[@]}"; do
                [ "$other" = "$name" ] || [ "${final[$other]}" != "${final[$name]}" ] && continue
                [ "$name" = "$1" ] && echo "ssot-config.sh: refused ${source[$name]}: collides with ${other} (keeping redis-databases.yaml)" >&2
                unset "accepted[$name]"
                changed=1
                break
            done
        done
    done
    echo "${accepted[$1]:-${yaml[$1]}}"
}

# No AUTOBOT_REDIS_DB_* is exported from here: a script asks autobot_redis_db, and exporting
# resolved values would turn them into overrides that the next lookup has to vet (#19232).

# TimeoutConfig.api -- frontend API timeout in ms (#17856 row 6)
: "${AUTOBOT_API_TIMEOUT:=60000}"

# MiscConfig / standalone fields
: "${AUTOBOT_NOVNC_PATH:=/opt/novnc}"
: "${NETWORK_SUBNET:=}"

# ---------------------------------------------------------------------------
# 3b. #14173 -- the four var families #14041 deliberately left unexported
#     because nothing defined them anywhere. Each now has a real SSOT field
#     in autobot_shared/ssot_config.py; values below mirror those defaults.
# ---------------------------------------------------------------------------

# PathConfig.management_ssh_key_path (alias AUTOBOT_SSH_KEY) -- distinct from
# PathConfig.ssh_key_path (AUTOBOT_SSH_KEY_PATH/SLM_SSH_KEY, #12429). This is
# the operator's own key, generated under $HOME by
# utilities/setup-ssh-keys.sh; ssh_key_path is the service account's key
# under /etc/autobot, deployed by Ansible. Deliberately NOT the same default
# -- see the field comment in ssot_ssh.py for the evidence.
: "${AUTOBOT_SSH_KEY:=${HOME}/.ssh/autobot_key}"

# PathConfig.ssh_user
: "${AUTOBOT_SSH_USER:=autobot}"

# MiscConfig.slm_node_id. #19322: SLM_NODE_ID is each host's own agent id; as the
# manager's id it is a deprecated alias, honoured (with a warning) only when the
# canonical name is unset -- the same order the SLM backend resolves them in.
if [ -z "${AUTOBOT_SLM_NODE_ID:-}" ] && [ -n "${SLM_NODE_ID:-}" ]; then
    echo "WARNING: SLM_NODE_ID is deprecated for the SLM manager's node id; set AUTOBOT_SLM_NODE_ID=${SLM_NODE_ID}" >&2
    AUTOBOT_SLM_NODE_ID="${SLM_NODE_ID}"
fi
: "${AUTOBOT_SLM_NODE_ID:=00-SLM-Manager}"

# VNC: network/network-config.sh is the only script that reads all four
# AUTOBOT_VNC_* names below. WEB is the noVNC/websockify HTTP port and runs
# on the same machine as the backend (Main/WSL) -- it now consolidates onto
# the two names that were already canonical (AUTOBOT_BACKEND_HOST,
# AUTOBOT_VNC_PORT) instead of carrying its own separate, coincidentally-equal
# literal. SERVER is the raw VNC protocol port (x11vnc), a genuinely separate
# concept with no prior SSOT source -- PortConfig.vnc_server's field comment
# has the derivation (5900 + vnc_display, corrected from the script's stale
# 5902 literal to 5901).
: "${AUTOBOT_VNC_WEB_HOST:=${AUTOBOT_BACKEND_HOST}}"
: "${AUTOBOT_VNC_WEB_PORT:=${AUTOBOT_VNC_PORT}}"
: "${AUTOBOT_VNC_SERVER_HOST:=${AUTOBOT_BACKEND_HOST}}"
: "${AUTOBOT_VNC_SERVER_PORT:=5901}"
# Login methods of a VNC server (TigerVNC -SecurityTypes); home: autobot_shared/ssot_vnc.py (#13148).
# Spaces around the list are dropped, and only spaces count as unset, as they do there.
# Read to the end, not to the first line: a list over two lines is refused below, not cut. `read` then ends with 1.
IFS=$' \t\n' read -r -d '' AUTOBOT_VNC_SECURITY_TYPES <<<"${AUTOBOT_VNC_SECURITY_TYPES:-}" || true
: "${AUTOBOT_VNC_SECURITY_TYPES:=VncAuth,TLSVnc}"

# ssot_vnc_security_types -- print the list for the script that is about to start a VNC server, or fail. The same rule
# as config.misc.vnc_login_methods: VncAuth is named, and no method that asks for no password (None, TLSNone,
# X509None). A function, so that a wrong value stops the scripts that start a server and none of the others.
ssot_vnc_security_types() {
    case ",${AUTOBOT_VNC_SECURITY_TYPES}," in
        *[Nn][Oo][Nn][Ee],* | *[!A-Za-z0-9,]* | *,,*) ;;
        *,VncAuth,*)
            printf '%s\n' "${AUTOBOT_VNC_SECURITY_TYPES}"
            return 0
            ;;
    esac
    echo "FATAL: AUTOBOT_VNC_SECURITY_TYPES must name VncAuth and no type without a password, got '${AUTOBOT_VNC_SECURITY_TYPES}'" >&2
    return 1
}

# NodeSource: the base URL and the Node major each have one home (#19662). The major is
# the repo-root .nvmrc; a checkout that does not ship it leaves NODE_MAJOR unset and the
# installers refuse rather than guess.
: "${AUTOBOT_NODESOURCE_BASE_URL:=https://deb.nodesource.com}"
if [ -z "${NODE_MAJOR:-}" ] && [ -r "${PROJECT_ROOT}/.nvmrc" ]; then
    NODE_MAJOR="$(sed -e 's/^v//' -e 's/[^0-9].*$//' -e q "${PROJECT_ROOT}/.nvmrc")"
fi
export AUTOBOT_NODESOURCE_BASE_URL NODE_MAJOR

export AUTOBOT_BACKEND_HOST AUTOBOT_FRONTEND_HOST AUTOBOT_NPU_WORKER_HOST \
    AUTOBOT_REDIS_HOST AUTOBOT_AI_STACK_HOST AUTOBOT_BROWSER_SERVICE_HOST \
    AUTOBOT_SLM_HOST AUTOBOT_CHROMADB_HOST \
    AUTOBOT_BACKEND_PORT AUTOBOT_BACKEND_TLS_PORT AUTOBOT_FRONTEND_PORT AUTOBOT_FRONTEND_HTTP_PORT AUTOBOT_FRONTEND_TLS_PORT AUTOBOT_NPU_WORKER_PORT AUTOBOT_NPU_WORKER_WINDOWS_PORT \
    AUTOBOT_REDIS_PORT AUTOBOT_AI_STACK_PORT AUTOBOT_BROWSER_SERVICE_PORT \
    AUTOBOT_VNC_PORT AUTOBOT_CHROMADB_PORT AUTOBOT_GRAFANA_PORT \
    AUTOBOT_REDIS_PASSWORD \
    AUTOBOT_API_TIMEOUT \
    AUTOBOT_NOVNC_PATH NETWORK_SUBNET \
    AUTOBOT_SSH_KEY AUTOBOT_SSH_USER AUTOBOT_SLM_NODE_ID \
    AUTOBOT_VNC_WEB_HOST AUTOBOT_VNC_WEB_PORT AUTOBOT_VNC_SERVER_HOST AUTOBOT_VNC_SERVER_PORT \
    AUTOBOT_VNC_SECURITY_TYPES

# ssot_load_env_files FILE... -- load more env files after this library. .env.base ships its
# hosts blank, to be filled per deployment: a blank AUTOBOT_*_HOST keeps the address already
# resolved here, so a caller never dials an empty host (#19316).
ssot_load_env_files() {
    local _file _name _exported
    _exported=" $(compgen -e | tr '\n' ' ')"
    local -A _resolved=()
    for _name in "${!AUTOBOT_@}"; do
        if [[ "${_name}" == *_HOST ]]; then _resolved[${_name}]="${!_name}"; fi
    done
    set -a
    for _file in "$@"; do
        # shellcheck source=/dev/null
        source "${_file}"
    done
    set +a
    for _name in "${!_resolved[@]}"; do
        [ -z "${!_name:-}" ] || continue
        if [[ "${_exported}" == *" ${_name} "* ]]; then
            export "${_name}=${_resolved[${_name}]}"
        else
            unset "${_name}" # a default stays a plain variable, as it was before the file blanked it
            printf -v "${_name}" '%s' "${_resolved[${_name}]}"
        fi
    done
    _autobot_note_ollama_environment # a loaded file's address reaches a child, so it counts
}

# ---------------------------------------------------------------------------
# 4. VMS associative array -- vm-management/status-all-vms.sh is the one script
#    in the 56 that never declares its own VMS array (its comment says "VMS
#    array is provided by ssot-config.sh"). Guarded so a caller that already
#    declared its own VMS (several other scripts in the 56 do) is untouched.
# ---------------------------------------------------------------------------
if ! declare -p VMS >/dev/null 2>&1; then
    declare -A VMS=(
        ["frontend"]="${AUTOBOT_FRONTEND_HOST}"
        ["npu-worker"]="${AUTOBOT_NPU_WORKER_HOST}"
        ["redis"]="${AUTOBOT_REDIS_HOST}"
        ["ai-stack"]="${AUTOBOT_AI_STACK_HOST}"
        ["browser"]="${AUTOBOT_BROWSER_SERVICE_HOST}"
    )
fi

# ---------------------------------------------------------------------------
# 5. The Ollama address clients dial (#18357). AUTOBOT_OLLAMA_HOST/PORT above are only two of
#    its inputs, so a script asks here; the precedence stays in autobot_shared.
# ---------------------------------------------------------------------------

# _autobot_repo_python ROOT -- the interpreter the checkout's own resolver accepts; non-zero in a tree without it.
_autobot_repo_python() {
    local resolver="$1/scripts/lib/hook-python.sh"
    [ -r "${resolver}" ] || return 1
    # shellcheck source=../../../../scripts/lib/hook-python.sh
    (. "${resolver}" && resolve_repo_python --root "$1" --require dotenv --require pydantic_settings) 2>/dev/null
}

# autobot_ollama_url -- print the URL the backend reading PROJECT_ROOT/.env dials; no output and
# non-zero when nothing can say. As in the backend, a variable the caller set outranks .env.
# A child of this shell also sees what .env exported, with any ${...} already filled in, so it can answer where we cannot.
_AUTOBOT_OLLAMA_QUERY_TIMEOUT_S=10
autobot_ollama_url() {
    local root text="" url py
    local -a limit=()
    command -v timeout >/dev/null 2>&1 && limit=(timeout "${_AUTOBOT_OLLAMA_QUERY_TIMEOUT_S}")
    root="$(cd "${PROJECT_ROOT}" 2>/dev/null && pwd)" || return 1
    if [ -e "${_AUTOBOT_OLLAMA_ENV_FILE}" ]; then
        text="$(cat "${_AUTOBOT_OLLAMA_ENV_FILE}" 2>/dev/null)" || return 1
    fi
    # The extra line keeps the input non-empty: no .env means the defaults, not "unknown".
    text="${text}"$'\n'"${_AUTOBOT_OLLAMA_CALLER}SSOT_SHELL_QUERY=1"
    for py in "${root}/autobot-backend/venv/bin/python" "${root}/venv/bin/python" "${root}/.venv/bin/python" repo; do
        [ "${py}" != repo ] || py="$(_autobot_repo_python "${root}")" || continue
        command -v "${py}" >/dev/null 2>&1 || continue
        url="$(cd / && printf '%s\n' "${text}" | PYTHONPATH="${root}" ${limit[@]+"${limit[@]}"} "${py}" -B -m autobot_shared.ssot_ollama_env_file 2>/dev/null)" || continue
        case "${url}" in
            http://* | https://*)
                printf '%s\n' "${url}"
                return 0
                ;;
        esac
    done
    return 1
}
