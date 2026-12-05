#!/bin/sh
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# THE entry point of every SLM frontend build (#22744): the `prebuild:slm` hook of `npm run build:slm`, which the
# ansible publisher, the self-sync publisher, build-publish-slm-frontend.sh, role_registry's post_sync_cmd and CI all
# run. Builds the ten non-English locale files (untracked) from en.json and autobot-frontend's locales:
#   1. fallback delivery: an input named in locale-inputs.txt that is absent is copied from a checkout
#      (SLM_LOCALE_CODE_SOURCE, default <root>/code_source), so a role sync running only `npm run build:slm` works;
#      one that is present is never overwritten -- the sync that delivered it owns its freshness;
#   2. verifies the generator, the inputs and autobot_shared are present at the install root, naming what is missing;
#   3. picks the interpreter: AUTOBOT_PYTHON, else the SLM backend venv's, else python3 on PATH (needs >= 3.14).
set -eu
pkg="$(cd "$(dirname "$0")/.." && pwd)"
root="$(dirname "$pkg")"
decl="$pkg/scripts/locale-inputs.txt"
inputs="$(sed -e '/^[[:space:]]*#/d' -e '/^[[:space:]]*$/d' "$decl")"
fail() { echo "gen-locales: $*" >&2; exit 1; }

src="${SLM_LOCALE_CODE_SOURCE:-$root/code_source}"
for rel in $inputs; do
    if [ ! -e "$root/$rel" ] && [ -d "$src" ]; then
        rsync -a --relative --mkpath --exclude=.env -- "$src/./$rel" "$root/" || fail "could not copy $rel from $src"
    fi
done

for rel in $inputs autobot_shared/__init__.py; do
    [ -e "$root/$rel" ] ||
        fail "$root/$rel is missing; deliver the paths in scripts/locale-inputs.txt and autobot_shared"
done

py="${AUTOBOT_PYTHON:-}"
[ -n "$py" ] || { py="$root/autobot-slm-backend/venv/bin/python3"; [ -x "$py" ] || py=python3; }
PYTHONPATH="$root" "$py" -c 'import autobot_shared.locale_tree' 2>/dev/null ||
    fail "$py cannot import autobot_shared.locale_tree; it needs Python >= 3.14 (set AUTOBOT_PYTHON)"
cd "$pkg"
exec "$py" ../scripts/lift_locale_translations.py --repo-root .. --app autobot-slm-frontend/src/locales
