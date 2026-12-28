#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
# Sourced by install-bare-metal.sh, which provides AUTOBOT_USER, AUTOBOT_GROUP, INSTALL_DIR and log_error.

# model_cache_write_path <service>: for the backend, create the model cache it loads from and print the
# ReadWritePaths entry for it (leading space, quoted, "-" so that a folder removed later does not stop the
# unit). The unit's ProtectSystem=strict makes everything else read-only, so a model download could not be
# written there (#24022). The cache stays where it already is: HF_HUB_CACHE or HF_HOME from .env when set,
# else the service user's home. Returns 1, with the reason on stderr, when it cannot be prepared.
model_cache_write_path() {
    [[ "$1" == "backend" ]] || return 0
    local cache dir home
    cache="$(_env_file_value HF_HUB_CACHE)"
    [[ -n "${cache}" ]] || cache="$(_env_file_value HF_HOME)"
    if [[ -z "${cache}" ]]; then
        home="$(getent passwd "${AUTOBOT_USER}" | cut -d: -f6)"
        [[ -n "${home}" ]] || { log_error "Model cache: no home folder for ${AUTOBOT_USER}" >&2; return 1; }
        cache="${home}/.cache/huggingface"
    fi
    [[ "${cache}" == /* && "${cache}" != *\"* ]] || { log_error "Model cache: not a usable path: ${cache}" >&2; return 1; }
    for dir in "${cache%/*}/" "${cache}"; do
        # only a missing folder is created: one that exists keeps its owner and mode
        [[ -d "${dir}" ]] && continue
        install -d -o "${AUTOBOT_USER}" -g "${AUTOBOT_GROUP}" "${dir}" >&2 ||
            { log_error "Model cache: could not create ${dir}" >&2; return 1; }
    done
    printf ' "-%s"' "${cache}"
}

# The last value of <name> in the installed .env, without surrounding quotes and without trailing blanks
# or a carriage return; empty when unset.
_env_file_value() {
    local env_file="${INSTALL_DIR}/.env"
    [[ -f "${env_file}" ]] || return 0
    sed -n "s/^[[:space:]]*$1=//p" "${env_file}" | tail -n 1 | sed -e 's/[[:space:]]*$//' -e 's/^["'"'"']//' -e 's/["'"'"']$//' -e 's/[[:space:]]*$//'
}
