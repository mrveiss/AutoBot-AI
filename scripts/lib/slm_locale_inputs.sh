#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Delivers the SLM locale generator's inputs (#22744) to a remote install root over ssh, for the shell syncs
# (sync-frontend.sh, bootstrap-slm.sh). The list is not kept here: it is
# autobot-slm-frontend/scripts/locale-inputs.txt, the one declaration the build entry point
# (autobot-slm-frontend/scripts/gen-locales.sh), the ansible task and the self-sync read too.

# slm_locale_inputs_rsync <repo-root> <user@host:install-root/> <ssh command>
slm_locale_inputs_rsync() {
    local root="$1" dest="$2" ssh_cmd="$3" rel
    local sources=()
    while IFS= read -r rel; do
        sources+=("./${rel}")
    done < <(sed -e '/^[[:space:]]*#/d' -e '/^[[:space:]]*$/d' "${root}/autobot-slm-frontend/scripts/locale-inputs.txt")
    # --relative from the repo root recreates each path below the install root; --delete acts inside those paths only.
    (cd "${root}" && rsync -az --chmod=o-w --relative --mkpath --delete --exclude=.env \
        -e "${ssh_cmd}" -- "${sources[@]}" "${dest}")
}
