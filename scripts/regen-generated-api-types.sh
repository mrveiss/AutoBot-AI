#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Regenerate the committed OpenAPI-derived TypeScript (#21728) with the recipe the generated-types gate
# runs (.github/workflows/_gate-generated-types.yml): the schema is dumped offline from the app factory,
# so no running backend, Redis, database or vault is needed (CI's runner has none of them).
#
# Usage: scripts/regen-generated-api-types.sh [main|slm]...     (no argument: both)
#   main  autobot-frontend/src/types/generated/api.ts
#   slm   autobot-slm-frontend/openapi.json and autobot-slm-frontend/src/types/generated/api.ts
#
# The pre-commit hooks `regen-generated-api-types-main` / `-slm` run this when a backend router or schema
# file is staged. A regenerated file that differs from the committed one leaves the tree modified, and
# pre-commit fails the commit on that, so drift is caught before push (stage the regenerated file).
# The CI auto-fix job stays commit-free (#15362).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# #21163: the one hook interpreter resolver, never whichever python3 is first on PATH.
# shellcheck source=lib/hook-python.sh
. "$ROOT/scripts/lib/hook-python.sh"
PY="$(resolve_repo_python --require fastapi)" || {
    echo "regen-api-types: no Python with the backend dependencies (fastapi); cannot dump the schema" >&2
    exit 1
}

SCRATCH="$(mktemp -d)"
trap 'rm -r -- "$SCRATCH"' EXIT

# openapi_ts FRONTEND_DIR SCHEMA: the gate's openapi-typescript step, from the frontend's own lockfile.
openapi_ts() {
    local dir=$1 schema=$2
    if [ ! -x "$dir/node_modules/.bin/openapi-typescript" ]; then
        echo "regen-api-types: $dir/node_modules has no openapi-typescript; run 'npm ci' in $dir first" >&2
        return 1
    fi
    (cd "$dir" && npx --no-install openapi-typescript "$schema" -o src/types/generated/api.ts --additional-properties)
}

regen_main() {
    PYTHONPATH="$ROOT:$ROOT/autobot-backend${PYTHONPATH:+:$PYTHONPATH}" \
        "$PY" scripts/audit_api_wiring.py --dump-openapi "$SCRATCH/main.json" --no-websocket-paths
    openapi_ts autobot-frontend "$SCRATCH/main.json"
}

# The SLM schema is written the way the gate writes it: x-websocket-paths dropped, keys sorted, indent 2.
regen_slm() {
    PYTHONPATH="$ROOT:$ROOT/autobot-slm-backend${PYTHONPATH:+:$PYTHONPATH}" \
        "$PY" scripts/audit_api_wiring.py --dump-slm-openapi "$SCRATCH/slm.raw.json"
    "$PY" -I - "$SCRATCH/slm.raw.json" autobot-slm-frontend/openapi.json <<'EOF'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as src:
    schema = json.load(src)
schema.pop("x-websocket-paths", None)
with open(sys.argv[2], "w", encoding="utf-8") as out:
    json.dump(schema, out, indent=2, sort_keys=True, ensure_ascii=False)
    out.write("\n")
EOF
    openapi_ts autobot-slm-frontend openapi.json
}

targets=("$@")
[ ${#targets[@]} -eq 0 ] && targets=(main slm)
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
