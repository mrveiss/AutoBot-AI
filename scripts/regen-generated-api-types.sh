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
# Usage: scripts/regen-generated-api-types.sh                  regenerate both
#        scripts/regen-generated-api-types.sh main|slm [FILE...]
#   main  autobot-frontend/src/types/generated/api.ts
#   slm   autobot-slm-frontend/openapi.json and autobot-slm-frontend/src/types/generated/api.ts
#   FILE  the staged files pre-commit passes: the target is regenerated only when one of them can shape
#         the schema (defines a router, a route or a pydantic model, or is the dumper), so commits that
#         touch neither skip the ~45 s dump. Routers live in a dozen directories, so this reads content
#         rather than a directory list.
#
# The pre-commit hooks `regen-generated-api-types-main` / `-slm` run this on staged backend Python. A
# regenerated file that differs from the committed one leaves the tree modified, and pre-commit fails the
# commit on that, so drift is caught before push (stage the regenerated file). The CI auto-fix job stays
# commit-free (#15362); CI's pre-commit sweep skips these hooks because verify-generated-types is its gate.
# Not caught here (the gate still catches it): a commit whose only schema change is deleting a router.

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
# shellcheck source=lib/hook-python.sh
. "$ROOT/scripts/lib/hook-python.sh"
PY="$(resolve_repo_python --require fastapi)" || {
    echo "regen-api-types: no Python with the backend dependencies (fastapi); cannot dump the schema" >&2
    exit 1
}

# The schema's text depends on these packages' exact versions (a stale fastapi drops `Format: binary` from
# upload fields), so an interpreter that does not carry the constraints/shared.txt pins would write a file
# CI rejects. Refuse instead; scripts/setup-ci-parity-env.sh builds a matching venv.
"$PY" -I - constraints/shared.txt fastapi pydantic pydantic-core starlette <<'EOF' || exit 1
import re
import sys
from importlib.metadata import PackageNotFoundError, version

with open(sys.argv[1], encoding="utf-8") as constraints:
    pins = dict(re.findall(r"(?m)^([A-Za-z0-9_.-]+)==([^\s#]+)", constraints.read()))
stale = []
for name in sys.argv[2:]:
    try:
        installed = version(name)
    except PackageNotFoundError:
        installed = "not installed"
    if installed != pins.get(name):
        stale.append(f"{name} {installed} (constraints/shared.txt pins {pins.get(name)})")
if stale:
    print(f"regen-api-types: {sys.executable} does not match the pins: " + "; ".join(stale), file=sys.stderr)
    print("regen-api-types: run scripts/setup-ci-parity-env.sh, then commit with the venv it builds activated",
          file=sys.stderr)
    sys.exit(1)
EOF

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
    mkdir -p data logs static config  # the gate's own setup: the app factory expects these to exist
    PYTHONPATH="$ROOT:$ROOT/autobot-backend${PYTHONPATH:+:$PYTHONPATH}" \
        "$PY" scripts/audit_api_wiring.py --dump-openapi "$SCRATCH/main.json" --no-websocket-paths
    openapi_ts autobot-frontend "$SCRATCH/main.json"
}

# The SLM schema is written the way the gate writes it: x-websocket-paths dropped, keys sorted, indent 2.
regen_slm() {
    mkdir -p data logs static config autobot-slm-backend/data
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
