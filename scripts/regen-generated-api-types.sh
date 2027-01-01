#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The ONE recipe for the committed OpenAPI-derived TypeScript (#21728, #22926). The pre-commit hooks, both
# `npm run gen:types` scripts, the generated-types gate (.github/workflows/_gate-generated-types.yml) and its
# autofix action all call it. The schema is dumped offline from the app, so no running backend, Redis,
# database or vault is needed.
#
# Usage: scripts/regen-generated-api-types.sh [OPTION...]                   regenerate both
#        scripts/regen-generated-api-types.sh [OPTION...] main|slm [FILE...]
#   main  autobot-frontend/src/types/generated/api.ts
#   slm   autobot-slm-frontend/src/types/generated/api.ts (its openapi.json input is git-ignored, #22745)
#   FILE  the staged files pre-commit passes: the target is regenerated only when one of them can shape
#         the schema (defines a router, a route or a pydantic model, or is the dumper), so commits that
#         touch neither skip the ~45 s dump. Routers live in a dozen directories, so this reads content
#         rather than a directory list.
#   --no-install       CI: the job prepared the interpreter and node_modules; build and download nothing,
#                      and fail when either does not match its pins.
#   --schema-only      write the schema dump and stop (main: autobot-frontend/openapi.json).
#   --schema-out PATH  keep the main schema dump at PATH, relative to the repository root.
#
# The pre-commit hooks `regen-generated-api-types-main` / `-slm` run this on staged backend Python. A
# regenerated file that differs from the committed one leaves the tree modified, and pre-commit fails the
# commit on that, so drift is caught before push (stage the regenerated file). The CI auto-fix job stays
# commit-free (#15362); CI's pre-commit sweep skips these hooks because verify-generated-types is its gate.
# Without --no-install, where a frontend's node_modules lacks the lockfile's openapi-typescript, the first run
# installs that tree into a cache (scripts/lib/hook-node.sh); it needs network access.
# Not caught by the hooks (the gate still catches it): a commit whose only schema change is deleting a router.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# shapes_schema FILE...: true when any file can change the OpenAPI schema.
shapes_schema() {
    local f
    for f in "$@"; do
        case "$f" in autobot_shared/openapi_schema.py | scripts/audit_api_wiring.py) return 0 ;; esac
        [ -f "$f" ] && grep -qE 'APIRouter\(|@[A-Za-z_]*router\.|BaseModel\b|response_model' -- "$f" && return 0
    done
    return 1
}

NO_INSTALL=() SCHEMA_ONLY="" SCHEMA_OUT=""
while [ $# -gt 0 ]; do
    case "$1" in
        --no-install) NO_INSTALL=(--no-install) ;;
        --schema-only) SCHEMA_ONLY=1 ;;
        --schema-out)
            SCHEMA_OUT="${2:?regen-api-types: --schema-out needs a path}"
            shift
            ;;
        *) break ;;
    esac
    shift
done

if [ $# -eq 0 ]; then
    targets=(main slm)
else
    case "$1" in
        main | slm) targets=("$1") ;;
        *)
            echo "regen-api-types: unknown target '$1' (expected main or slm)" >&2
            exit 2
            ;;
    esac
    shift
    if [ $# -gt 0 ] && ! shapes_schema "$@"; then
        exit 0  # no staged file can change the schema: nothing to regenerate
    fi
fi

# #21163: the one hook interpreter resolver, never whichever python3 is first on PATH.
# The schema's text depends on the constraints/shared.txt pins of these packages (a stale fastapi drops
# `Format: binary` from upload fields), so an interpreter that does not carry them would write a file CI
# rejects. resolve_pinned_python (#22937) uses a matching interpreter as-is and otherwise builds, once, a
# cached venv from the CI gate's own requirements under those constraints; nothing to set up by hand.
# The gate passes --no-install: $VIRTUAL_ENV or the job's own python is used, never a second venv.
# shellcheck source=lib/hook-python.sh
. "$ROOT/scripts/lib/hook-python.sh"
# shellcheck source=lib/hook-node.sh
. "$ROOT/scripts/lib/hook-node.sh"
requirements_for() {
    case "$1" in
        main) echo "requirements-ci.txt" ;;
        slm) echo "autobot-slm-backend/requirements.txt" ;;
    esac
}
SCHEMA_PINS="fastapi pydantic pydantic-core starlette"
PY_MAIN="" PY_SLM=""
for target in "${targets[@]}"; do
    py="$(resolve_pinned_python --constraints constraints/shared.txt --pins "$SCHEMA_PINS" \
        --requirements "$(requirements_for "$target")" ${NO_INSTALL[@]+"${NO_INSTALL[@]}"})" || {
        echo "regen-api-types: cannot get a Python carrying the pinned backend dependencies for $target" >&2
        exit 1
    }
    case "$target" in main) PY_MAIN="$py" ;; slm) PY_SLM="$py" ;; esac
done

SCRATCH="$(mktemp -d)"
trap 'rm -r -- "$SCRATCH"' EXIT

# openapi_ts FRONTEND_DIR SCHEMA PYTHON: openapi-typescript, at the version of the frontend's own lockfile.
openapi_ts() {
    local dir=$1 schema=$2 py=$3 bin
    bin="$(resolve_openapi_typescript "$ROOT" "$dir" "$py" ${NO_INSTALL[@]+"${NO_INSTALL[@]}"})" || {
        echo "regen-api-types: cannot get openapi-typescript for $dir from its lockfile" >&2
        return 1
    }
    (cd "$dir" && "$bin" "$schema" -o src/types/generated/api.ts --additional-properties)
}

# dump_failed APP: the two causes a dump exits 1 on (#23076).
dump_failed() {
    echo "::error::$1 OpenAPI dump failed — cannot regenerate or verify generated types."
    echo "Two causes exit here (#23076): the app does not import cleanly (in CI: see startup-import-smoke),"
    echo "or publishable_spec refused a spec pattern; the stderr lines above name which defect it was."
    return 1
}

# The main schema goes to scratch unless it is asked for: --schema-out, or --schema-only's default.
regen_main() {
    local schema="$SCRATCH/main.json"
    [ -z "$SCHEMA_ONLY" ] || schema="$ROOT/autobot-frontend/openapi.json"
    [ -z "$SCHEMA_OUT" ] || case "$SCHEMA_OUT" in
        /*) schema="$SCHEMA_OUT" ;;
        *) schema="$ROOT/$SCHEMA_OUT" ;;
    esac
    mkdir -p data logs static config  # the app factory expects these to exist
    PYTHONPATH="$ROOT:$ROOT/autobot-backend${PYTHONPATH:+:$PYTHONPATH}" \
        "$PY_MAIN" scripts/audit_api_wiring.py --dump-openapi "$schema" --no-websocket-paths ||
        dump_failed Backend || return 1
    [ -n "$SCHEMA_ONLY" ] || openapi_ts autobot-frontend "$schema" "$PY_MAIN"
}

# The dump already has prose stripped (strip_prose, #22745); the file is git-ignored input, never committed.
regen_slm() {
    mkdir -p data logs static config autobot-slm-backend/data
    PYTHONPATH="$ROOT:$ROOT/autobot-slm-backend${PYTHONPATH:+:$PYTHONPATH}" \
        "$PY_SLM" scripts/audit_api_wiring.py \
        --dump-slm-openapi autobot-slm-frontend/openapi.json --no-websocket-paths ||
        dump_failed "SLM backend" || return 1
    [ -n "$SCHEMA_ONLY" ] || openapi_ts autobot-slm-frontend openapi.json "$PY_SLM"
}

for target in "${targets[@]}"; do
    case "$target" in
        main) regen_main ;;
        slm) regen_slm ;;
        *)
            echo "regen-api-types: unknown target '$target' (expected main or slm)" >&2
            exit 2
            ;;
    esac
done
