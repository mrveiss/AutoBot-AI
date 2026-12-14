#!/bin/sh
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# THE entry point of every SLM frontend build (#22744): the `prebuild:slm` hook of `npm run build:slm`, which the
# ansible publisher, the self-sync publisher, build-publish-slm-frontend.sh, role_registry's post_sync_cmd and CI all
# run. Builds the ten non-English locale files (untracked) from en.json and autobot-frontend's locales:
#   1. refresh: when a code source exists (SLM_LOCALE_CODE_SOURCE, else SLM_REPO_PATH, else <root>/code_source)
#      every input named in locale-inputs.txt is re-copied from it on every run, overwriting, so a role sync
#      that rsyncs only this package (role_registry's post_sync_cmd) never builds from a stale generator or stale
#      autobot-frontend locales;
#      with no code source the existing inputs are kept and the log says they were used unrefreshed;
#   2. verifies every declared input (generator, locales, the autobot_shared modules it imports) is present;
#   3. picks the interpreter: AUTOBOT_PYTHON, else the SLM backend venv's, else python3 on PATH (needs >= 3.14).
set -eu
pkg="$(cd "$(dirname "$0")/.." && pwd)"
root="$(dirname "$pkg")"
decl="$pkg/scripts/locale-inputs.txt"
fail() { echo "gen-locales: $*" >&2; exit 1; }
# shellcheck source=locale-inputs-lib.sh
. "$pkg/scripts/locale-inputs-lib.sh"
inputs="$(locale_inputs_list "$decl")" || exit 1

# refresh_inputs <code-source>: copy every declared input over its install-root copy; a directory entry (trailing
# slash) also drops files the source no longer has, a file entry never touches its siblings.
refresh_inputs() {
    while IFS= read -r rel; do
        flags="-a"
        case "$rel" in */) flags="-a --delete" ;; esac
        # shellcheck disable=SC2086
        rsync $flags --relative --mkpath --exclude=.env -- "$1/./$rel" "$root/" ||
            fail "could not copy $rel from $1 into $root/$rel (is $root/$rel writable by $(id -un)?)"
    done <<EOF_INPUTS
$inputs
EOF_INPUTS
}

src="${SLM_LOCALE_CODE_SOURCE:-${SLM_REPO_PATH:-$root/code_source}}"
if [ -d "$src" ]; then
    refresh_inputs "$src"
else
    echo "gen-locales: no code source at $src; using the generator inputs already under $root, unrefreshed" >&2
fi

while IFS= read -r rel; do
    [ -e "$root/$rel" ] ||
        fail "$root/$rel is missing; deliver the paths in scripts/locale-inputs.txt"
done <<EOF_INPUTS
$inputs
EOF_INPUTS

py="${AUTOBOT_PYTHON:-}"
[ -n "$py" ] || { py="$root/autobot-slm-backend/venv/bin/python3"; [ -x "$py" ] || py=python3; }
if ! import_err="$(PYTHONPATH="$root" "$py" -c 'import autobot_shared.locale_tree' 2>&1)"; then
    fail "$py cannot import autobot_shared.locale_tree; it needs Python >= 3.14 (set AUTOBOT_PYTHON): $import_err"
fi
cd "$pkg"
exec "$py" ../scripts/lift_locale_translations.py --repo-root .. --app autobot-slm-frontend/src/locales
