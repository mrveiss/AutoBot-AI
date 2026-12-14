#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot SLM Frontend - Build & Publish Script (#15650, #15689, #15659)
#
# The shell equivalent of the ONE way provisioning builds and publishes the
# SLM frontend on the Ansible side:
#   autobot-slm-backend/ansible/roles/_shared/tasks/build_publish_slm_frontend.yml
# and the Python self-sync side: autobot-slm-backend/services/slm_frontend_build.py
#
# vite empties its outDir before writing, so a build that fails leaves the
# directory it targeted with nothing in it. nginx serves the SLM bundle with
# `try_files $uri $uri/ /slm/index.html` and autoindex off, so a missing
# index.html answers 403 for EVERY path under /slm/ (#15430, #15462). So a
# build goes into a directory nothing is serving and is published only after
# it is proven to carry a real entry point; a failed or partial build leaves
# the previously working bundle serving and this script exits non-zero
# loudly -- nothing here downgrades a build failure to a warning, which is
# exactly what #15650/#15689 found `bootstrap-slm.sh` doing.
#
# Layout (#15610), identical to both other implementations:
#   dist-<build-id>/     one directory per build; immutable once published
#   current -> dist-<id> THE served path; only ever created, or replaced by a
#                        single rename(2). It never resolves to nothing.
#   previous -> dist-<older-id>  the bundle `current` replaced -- the
#                        rollback target.
#
# Run with the SLM frontend package directory (the one holding package.json
# and the served `current` symlink, e.g. /opt/autobot/autobot-slm-frontend) as
# the current working directory. Two shell entry points install and invoke
# this SAME file rather than each carrying their own copy of the logic:
#   autobot-infrastructure/autobot-slm-backend/scripts/bootstrap-slm.sh
#   sync-frontend.sh
#
# The build is `npm run build:slm`, whose prebuild hook (scripts/gen-locales.sh, #22744) is the one entry point that
# verifies the locale generator's inputs, picks the python and generates the untracked locales. The callers deliver
# the inputs (sync-frontend.sh, bootstrap-slm.sh); nothing here plumbs a python.
#
# Env:
#   SLM_FRONTEND_RELEASE_KEEP  bundles retained after a publish (default 3 --
#                              same name and default as slm_frontend_build.py
#                              and inventory/group_vars/all.yml's
#                              slm_frontend_release_keep).
#   SLM_FRONTEND_BUILD_SCRIPT  npm script to build with (default build:slm). The user frontend's
#                              post-sync passes `build`: it has no dedicated production script
#                              (#15889), the same override roles/_shared/tasks/build_publish_slm_frontend.yml
#                              takes as slm_frontend_publish_build_script.
#   SLM_SYSTEMD_UNIT_DIR       where installed units live (default /etc/systemd/system); the legacy
#                              dist/ is kept while a unit there still names <dir>/dist/index.html (#15648).
#   SLM_FRONTEND_PUBLISH_LOCK_WAIT_SECONDS  seconds to wait for another publish of this directory to finish
#                              (default 900 -- same name and default as slm_frontend_build.py). On timeout
#                              this exits non-zero with `current` untouched (#22819).

set -euo pipefail

release_keep="${SLM_FRONTEND_RELEASE_KEEP:-3}"
build_script="${SLM_FRONTEND_BUILD_SCRIPT:-build:slm}"
unit_dir="${SLM_SYSTEMD_UNIT_DIR:-/etc/systemd/system}"
lock_wait="${SLM_FRONTEND_PUBLISH_LOCK_WAIT_SECONDS:-900}"
# Same bounds as slm_frontend_build.py (env_int_clamped, 1..3600): surrounding whitespace is trimmed and an
# optional sign accepted, as Python's int(str.strip()) does; a non-numeric value falls back to the default,
# a negative one clamps to 1 and an over-long digit string to 3600 (compared by length first, so bash integer
# arithmetic never overflows). The registered range documents this; only code enforces it.
lock_wait="${lock_wait#"${lock_wait%%[![:space:]]*}"}"
lock_wait="${lock_wait%"${lock_wait##*[![:space:]]}"}"
if [[ "${lock_wait}" =~ ^[-+]?[0-9]+$ ]]; then
    lock_digits="${lock_wait#[-+]}"
    lock_digits="${lock_digits#"${lock_digits%%[!0]*}"}"
    if [[ "${lock_wait}" == -* ]] || ((${#lock_digits} == 0)); then
        lock_wait=1
    elif ((${#lock_digits} > 4)); then
        lock_wait=3600
    else
        lock_wait=$((10#${lock_digits}))
        if ((lock_wait > 3600)); then lock_wait=3600; fi
    fi
else
    lock_wait=900
fi
# The per-root lock file (#22819): the same name services/deploy_artifacts.py declares, so this script,
# the Ansible task and slm_frontend_build.py exclude one another. Not a `dist-*` directory, so the prune
# below never matches it, and nothing below removes it.
lock_file=".publish.lock"

if [[ ! -f package.json ]]; then
    echo "FATAL: package.json not found in $(pwd) -- run this from the SLM frontend directory" >&2
    exit 1
fi

# Held on fd 9 until this script exits, so it spans the seed, build, flip, prune and legacy removal below:
# two publishes of one root never interleave (a prune cannot delete a build still being written).
[[ -e "${lock_file}" ]] || : > "${lock_file}"
exec 9< "${lock_file}"
if ! flock -w "${lock_wait}" 9; then
    echo "FATAL: could not take the publish lock ${lock_file} within ${lock_wait}s" \
        "-- another publish of $(pwd) is running. current was NOT touched." >&2
    exit 1
fi

# Seed `current` from a pre-#15610 dist/ BEFORE the build runs, so the served
# path resolves even if the build below then fails -- the #15557 invariant: a
# failed build leaves the previous bundle serving.
if [[ ! -e current ]] && [[ ! -L current ]] && [[ -d dist ]]; then
    ln -s dist current
    echo "Seeded current -> dist (adopting the pre-#15610 layout)"
fi

build_id="$(date -u +%Y%m%dT%H%M%S%3NZ)"
build_dir="dist-${build_id}"

echo "Building the frontend into ${build_dir} (npm run ${build_script})..."
# build:slm = "VITE_API_URL=/slm vite build". The SLM UI is always served
# under `location /slm/` and vite.config sets base /slm/; a plain
# `npm run build` bakes in the wrong API base and the dashboard calls the
# user backend's endpoints instead (#9563, #9710, #10435, #15650).
build_rc=0
# `9>&-`: the build and every process it leaves behind must not inherit the lock descriptor, or a
# lingering child would keep the lock after this script exits.
npm run "${build_script}" -- --outDir "${build_dir}" --emptyOutDir 9>&- || build_rc=$?
if [[ "${build_rc}" -ne 0 ]]; then
    echo "FATAL: SLM frontend build failed (rc=${build_rc}). current was NOT touched -- the previous bundle is still being served." >&2
    exit 1
fi

# Size as well as existence: a zero-byte index.html satisfies nginx's
# try_files and then serves a blank page, which no health check notices.
# A regular file too: a directory named index.html has a nonzero size.
if [[ ! -f "${build_dir}/index.html" || ! -s "${build_dir}/index.html" ]]; then
    echo "FATAL: ${build_dir}/index.html is missing or empty -- publishing it would make every /slm/ path answer 403. current was NOT touched." >&2
    exit 1
fi

# Read before the flip, because after it `current` names the new bundle.
previous_target=""
if [[ -L current ]]; then
    previous_target="$(readlink current)"
fi

# THE publish. One rename(2) over a symlink: `current` goes straight from the
# old bundle to the new one, with no instant at which it resolves to nothing.
# `ln -sfn <target> current` on its own is NOT this -- GNU ln unlinks the old
# name and then creates the new one, which is the window this replaces.
ln -sfn "${build_dir}" .current.next
mv -T .current.next current
echo "Published ${build_dir} -> current"

if [[ -n "${previous_target}" ]]; then
    ln -sfn "${previous_target}" .previous.next
    mv -T .previous.next previous
fi

# Bounded, or the disk grows by one bundle per deploy forever. Build ids are
# UTC timestamps, so a reverse lexicographic sort of the names IS newest-first.
# The targets of `current` and `previous` are excluded by name rather than
# trusted to fall inside the kept window -- a rollback moves `current` to an
# older bundle, and pruning the bundle being served is the outage this script
# exists to prevent.
keep_current="$(readlink current || true)"
keep_previous="$(readlink previous || true)"
find . -maxdepth 1 -type d -name 'dist-*' -printf '%f\n' \
    | LC_ALL=C sort -r \
    | tail -n +"$((release_keep + 1))" \
    | while IFS= read -r bundle; do
        if [[ "${bundle}" != "${keep_current}" ]] && [[ "${bundle}" != "${keep_previous}" ]]; then
            rm -rf -- "${bundle}"
            echo "Pruned ${bundle}"
        fi
    done

# #15648: the pre-#15610 dist/ is build output this helper owns, like dist-<id>. Removed only once
# nothing serves, rolls back to, or probes it: `current` and `previous` are both symlinks that resolve
# outside dist/, `current` serves a non-empty index.html, dist/ is a real directory, no installed unit
# (or *.service.d drop-in) still names <dir>/dist/index.html (an unreadable unit, or a unit directory that cannot be
# listed or does not exist, counts
# as naming it), and the enabled nginx configuration does not reference <dir>/dist as a path component
# (dist-<id> and dist.previous do not match). The configuration is read with `sudo -n nginx -T`, which
# follows every include so no site-config path is spelled here; it needs privilege, and when it cannot be
# read the removal is refused. Mirrors _remove_legacy_dist in services/slm_frontend_build.py.
nginx_references_legacy_dist() {
    local dump p esc pattern="" sep=""
    dump="$(sudo -n nginx -T 2> /dev/null)" || return 0
    for p in "$(pwd)" "$(pwd -P)"; do
        esc="$(printf '%s' "${p}/dist" | sed 's/[][\.*^$+?(){}|]/\\&/g')"
        pattern="${pattern}${sep}${esc}"
        sep="|"
    done
    local grep_rc=0
    grep -qE "(${pattern})([^A-Za-z0-9_.-]|\$)" <<< "${dump}" || grep_rc=$?
    [[ "${grep_rc}" -ne 1 ]]
}

# Every installed *.service and its *.service.d/*.conf drop-ins, one per line. Non-zero when the unit
# directory cannot be listed: `compgen -G` reads that as "no match", which would skip the unit scan.
list_unit_files() {
    find "${unit_dir}" -maxdepth 1 -name '*.service' || return 1
    find "${unit_dir}" -mindepth 2 -maxdepth 2 -path '*.service.d/*' -name '*.conf'
}

# 0 when no installed unit or drop-in names <dir>/dist/index.html; 1 otherwise. A file that cannot be read
# (grep rc 2) or a unit directory that cannot be listed counts as naming it: refuse what cannot be proven safe.
units_do_not_name_legacy_dist() {
    local files unit grep_rc
    files="$(list_unit_files)" || return 1
    while IFS= read -r unit; do
        [[ -n "${unit}" ]] || continue
        grep_rc=0
        grep -qsF -e "$(pwd)/dist/index.html" -e "$(pwd -P)/dist/index.html" -- "${unit}" || grep_rc=$?
        [[ "${grep_rc}" -eq 1 ]] || return 1
    done <<< "${files}"
    return 0
}

legacy_dist_is_removable() {
    [[ -L current && -L previous && -d dist && ! -L dist ]] || return 1
    local real_dist real_current real_previous
    real_dist="$(realpath dist)" || return 1
    real_current="$(realpath current)" || return 1
    real_previous="$(realpath previous)" || return 1
    case "${real_current}/" in "${real_dist}/"*) return 1 ;; esac
    case "${real_previous}/" in "${real_dist}/"*) return 1 ;; esac
    [[ -f current/index.html && -s current/index.html ]] || return 1
    [[ -d "${unit_dir}" ]] || return 1
    units_do_not_name_legacy_dist || return 1
    ! nginx_references_legacy_dist
}

# The check above reads the configuration on disc; reload nginx so its workers hold it before the removal (a
# run that rendered the site config but failed before its handler reloaded nginx would leave them on dist/).
# A failed reload refuses the removal; a failed removal only warns: the publish above has already flipped.
if legacy_dist_is_removable && sudo -n nginx -s reload > /dev/null 2>&1; then
    if rm -rf -- dist; then
        echo "Removed legacy dist (#15648)"
    else
        echo "WARNING: could not remove legacy dist" >&2
    fi
fi
