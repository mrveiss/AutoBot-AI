#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Delivers the SLM locale generator's inputs (#22744) to a remote install root over ssh, for the shell syncs
# (sync-frontend.sh, bootstrap-slm.sh). The list is not kept here: it is
# autobot-slm-frontend/scripts/locale-inputs.txt, the one declaration the build entry point
# (autobot-slm-frontend/scripts/gen-locales.sh), the ansible task and the self-sync read too.

# slm_locale_inputs_rsync <repo-root> <user@host:install-root/> <ssh command>
slm_locale_inputs_rsync() {
    local root="$1" dest="$2" ssh_cmd="$3" rel list
    local sources=()
    # shellcheck source=autobot-slm-frontend/scripts/locale-inputs-lib.sh
    . "${root}/autobot-slm-frontend/scripts/locale-inputs-lib.sh"
    # The shared reader validates every entry (no '..', '.', absolute, empty or leading '-').
    list="$(locale_inputs_list "${root}/autobot-slm-frontend/scripts/locale-inputs.txt")" || return 1
    while IFS= read -r rel; do
        [[ -n "${rel}" ]] && sources+=("./${rel}")
    done <<<"${list}"
    # --relative from the repo root recreates each path below the install root; --delete acts inside those paths only.
    (cd "${root}" && rsync -az --chmod=o-w --relative --mkpath --delete --exclude=.env \
        -e "${ssh_cmd}" -- "${sources[@]}" "${dest}")
}
