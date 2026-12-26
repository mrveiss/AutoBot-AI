#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The code sync step of a playbook (#14570): brings the code_source checkout to a branch or a commit.
#
# Every playbook run reads that one checkout, so only one sync may change it, and only while no run
# uses it. The SLM syncs under the lock before it starts a playbook and says so in STATE; then the files
# stay as they are. A playbook started by hand gives no STATE. For it this script takes the same lock as
# services/code_tree_lock.py: exclusively for the sync, then shared until that ansible-playbook ends, so
# that the SLM does not change the checkout under it. The lock stays also when the sync failed, because
# a playbook may go on without it.
#
# Usage: sync_code_tree.sh CHECKOUT REF [STATE]
#   STATE  done    the SLM synced the checkout; keep the files as they are
#          failed  the SLM tried and could not; report that, the playbook decides what it means
# Exit code 75: the checkout stayed in use by another run, so nothing here protects this one.
set -euo pipefail
umask 022 # the SLM's own user must be able to open the files that root creates here

readonly LOCK_WAIT_S="${SLM_CODE_TREE_UPDATE_WAIT_S:-900}"
readonly LOCK_BUSY=75

in_checkout() {
    git -c "safe.directory=${CHECKOUT}" -C "${CHECKOUT}" "$@"
}

is_remote_branch() {
    in_checkout show-ref --verify --quiet "refs/remotes/origin/$1"
}

# Chained with &&: a caller that tests the result switches `set -e` off in here.
sync_checkout() {
    local ref="$1"
    in_checkout fetch --prune origin || return 1
    if is_remote_branch "${ref}"; then
        in_checkout checkout --force -B "${ref}" "origin/${ref}"
    else
        in_checkout checkout --force --detach "${ref}"
    fi
}

# The playbook names REF in git commands, and the SLM may have synced another branch. Bring the local
# branch REF to what was fetched, without touching a file.
point_ref_at_origin() {
    local ref="$1"
    if is_remote_branch "${ref}" && [ "$(in_checkout branch --show-current)" != "${ref}" ]; then
        in_checkout update-ref "refs/heads/${ref}" "refs/remotes/origin/${ref}"
    fi
    in_checkout rev-parse --verify --quiet "${ref}^{commit}" >/dev/null || {
        echo "${CHECKOUT} has no branch or commit ${ref}." >&2
        return 1
    }
}

# The outermost ansible-playbook among this script's ancestors; empty when there is none on this machine.
playbook_pid() {
    local pid="${PPID}" found="" stat
    while [ "${pid}" -gt 1 ]; do
        # -c, not -q: grep must read all of it, or a closed pipe fails the pipeline.
        if tr '\0' '\n' <"/proc/${pid}/cmdline" | grep -c 'ansible-playbook$' >/dev/null; then
            found="${pid}"
        fi
        stat="$(<"/proc/${pid}/stat")"
        # "pid (name) state ppid ...": the name can hold spaces, so read after its closing bracket.
        read -r _ pid _ <<<"${stat##*) }"
    done
    echo "${found}"
}

# Whether this same playbook run already holds the lock: itself, when the SLM started it, or through an
# earlier call of this script (see hold_for_playbook).
held_for() {
    local pid="$1" lock="$2" args inode
    [ -n "${pid}" ] && [ -e "${lock}" ] || return 1
    inode="$(stat -c %i "${lock}")"
    # "1: FLOCK  ADVISORY  READ 1234 08:01:5678 0 EOF"
    if awk -v pid="${pid}" -v inode="${inode}" \
        '$2 == "FLOCK" && $5 == pid && $6 ~ (":" inode "$") { found = 1 } END { exit !found }' /proc/locks; then
        return 0
    fi
    for args in /proc/[0-9]*/cmdline; do
        if [ "$(tr '\0' ' ' 2>/dev/null <"${args}")" = "tail --pid=${pid} -f /dev/null ${lock} " ]; then
            return 0
        fi
    done 2>/dev/null
    return 1
}

# Keep descriptor 9's lock, now shared, in a process of its own that ends with the playbook. The lock file
# among its arguments only says what it holds; nothing is ever written to that file.
hold_for_playbook() {
    local pid="$1" lock="$2" tries=0
    if [ -z "${pid}" ]; then
        echo "No ansible-playbook found on this machine: ${CHECKOUT} is not locked for the rest of the run." >&2
        return 0
    fi
    flock --shared 9
    setsid tail --pid="${pid}" -f /dev/null "${lock}" </dev/null >/dev/null 2>&1 &
    # Not before it can be found: the playbook's next sync may follow at once.
    until held_for "${pid}" "${lock}" || [ "${tries}" -ge 40 ]; do
        tries=$((tries + 1))
        sleep 0.05
    done
}

# Sync by hand: under the exclusive lock, with the result kept for the runs that follow.
sync_by_hand() {
    local ref="$1" base lock state pid rc=0
    if [ ! -e "${CHECKOUT}/.git" ]; then
        echo "There is no code checkout at ${CHECKOUT}. Run install.sh on this host, which creates it." >&2
        return 1
    fi
    base="$(dirname "${CHECKOUT}")/.$(basename "${CHECKOUT}")"
    lock="${base}.lock"
    state="${base}.sync.json"
    pid="$(playbook_pid)"
    if held_for "${pid}" "${lock}"; then
        echo "This playbook run already holds ${CHECKOUT}, so it is not synced again."
        if grep -qs '"failure": *"' "${state}"; then
            echo "The last sync of ${CHECKOUT} failed; see the log of the SLM or the first sync of this run." >&2
            return 1
        fi
        point_ref_at_origin "${ref}"
        return
    fi
    # Opened for reading when it exists: a file that another user created can be locked, not written.
    [ -e "${lock}" ] || : >"${lock}"
    exec 9<"${lock}"
    if ! flock --exclusive --wait "${LOCK_WAIT_S}" --conflict-exit-code "${LOCK_BUSY}" 9; then
        echo "Another run is still using ${CHECKOUT} after ${LOCK_WAIT_S} seconds. Try again when it has ended." >&2
        return "${LOCK_BUSY}"
    fi
    if sync_checkout "${ref}" 9<&-; then
        rm -f "${state}" # what the SLM recorded about its own last sync no longer holds
    else
        rc=1
        rm -f "${state}"
        echo '{"failure": "a playbook started by hand could not sync the code"}' >"${state}"
    fi
    hold_for_playbook "${pid}" "${lock}"
    return "${rc}"
}

CHECKOUT="${1%/}"
readonly CHECKOUT
case "${3:-}" in
    done)
        echo "The SLM synced ${CHECKOUT} for this run."
        point_ref_at_origin "$2"
        ;;
    failed)
        echo "The SLM could not sync ${CHECKOUT} for this run; see its log." >&2
        exit 1
        ;;
    *)
        # The sync replaces this very file, so the shell must not read on in it afterwards.
        rc=0; sync_by_hand "$2" || rc=$?; exit "${rc}"
        ;;
esac
