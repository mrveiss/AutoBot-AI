# Frontend Type Generation from Backend OpenAPI

**Status:** Active (Issue #5209)
**Owner:** mrveiss

## Why

Core API-contract types (`ConnectorConfig`, `ConnectorStatus`, `KnowledgeStats`,
and many others) were previously declared **twice**:

- Once in Python (Pydantic models / dataclasses) under `autobot-backend/`
- Once in TypeScript (hand-written interfaces) under `autobot-frontend/src/types/`

When the backend added, renamed, or removed a field, the frontend silently kept
the old shape until a runtime bug surfaced. **Issue #5200** is a concrete
example — the connector response shape diverged from the declared frontend
interface and shipped to production.

This document describes the single-source-of-truth pipeline that eliminates
drift: FastAPI emits `/openapi.json` at runtime, and `openapi-typescript`
consumes it to produce TypeScript types that the frontend imports directly.

## Pipeline

```
FastAPI app
    │
    ▼
/openapi.json  ◀──  ground truth (Pydantic schemas)
    │
    ▼
openapi-typescript
    │
    ▼
autobot-frontend/src/types/generated/api.ts  ◀──  auto-generated, committed
    │
    ▼
autobot-frontend/src/types/api-contract.ts   ◀──  hand-written ergonomic aliases
    │
    ▼
application code (repositories, components, composables)
```

**Two layers, on purpose:**

- `generated/api.ts` is a verbatim dump of the OpenAPI schema. It's committed
  so CI can diff against it (see "CI enforcement" below) but is never
  hand-edited.
- `api-contract.ts` is the ergonomic re-export layer. It picks specific
  schemas from `components['schemas']['…']` and re-exports them under friendly
  names. This is the file application code imports from.

## How to run locally

**No running server is needed (#12363).** One script is the recipe (#22926). It dumps the schema offline from
the app and feeds it to `openapi-typescript`; `npm run gen:types`, the pre-commit hooks, the
`verify-generated-types` CI job and its autofix all call it:

```bash
scripts/regen-generated-api-types.sh        # both apps
scripts/regen-generated-api-types.sh main   # or: cd autobot-frontend && npm run gen:types
scripts/regen-generated-api-types.sh slm    # or: cd autobot-slm-frontend && npm run gen:types
```

`npm run gen:types:openapi` (the script's `--schema-only`) stops after writing `openapi.json`. That file is
git-ignored for both apps: regenerate, never commit it. `scripts/audit_api_wiring.py` is the dumper, and
`--no-websocket-paths` omits the audit-only `x-websocket-paths` key, so the dump is the schema a live server
serves.

### The pin check

`fastapi`, `pydantic`, `pydantic-core` and `starlette` change the generated text, so the script only dumps with
an interpreter carrying their exact `constraints/shared.txt` pins. It takes the first of these that meets the
Python version floor: an active venv, the repository's `venv/` or `.venv/`, then `python3.x` on PATH. If that one
has the pins it is used as it is; otherwise the script builds a pinned venv once, in
`~/.cache/autobot/hook-venvs/`, and reuses it. `openapi-typescript` comes from the
frontend's `node_modules` when it is the lockfile's version, else from a cached `npm ci`. Both first runs need
network access. CI passes `--no-install`: the job prepares both, and a mismatch fails instead.

### The pre-commit hook

`regen-generated-api-types-main` and `-slm` run the script when a staged backend file defines a router, a route
or a pydantic model. If the regenerated `api.ts` differs, the commit fails: stage the file and commit again.
CI's pre-commit sweep skips both hooks, because `verify-generated-types` is the gate. A commit whose only
schema change is deleting a router is caught by the gate, not by the hook.

This overwrites `src/types/generated/api.ts` in place. Commit the result
together with the backend change that motivated regeneration.

The generated `paths` interface is also what types `apiClient.call(...)`: the app's client binds it with
`import type { paths } from '@/types/generated/api'` (type-only, never in the bundle), so a changed route
shows up as a compile error at its callers (see `FRONTEND_API_CLIENTS.md`).

## CI enforcement

`verify-generated-types` (`.github/workflows/_gate-generated-types.yml`) regenerates both `api.ts` files with
the script and fails on any `git diff`. The contract is:

> **If CI says the generated types are stale, run `scripts/regen-generated-api-types.sh`, commit the diff, and
> push.**

This guarantees the repo always reflects the backend's real schema at HEAD.

### A generated `api.ts` is never hand-merged (#22821)

Both `src/types/generated/api.ts` files carry `-merge` in `.gitattributes` (the built-in binary merge). When a
merge or rebase conflicts on one, git keeps your copy with **no conflict markers** and leaves the path unmerged,
so it cannot be committed by accident. Resolve it by regenerating, not editing:

```bash
cd autobot-frontend   # or autobot-slm-frontend
npm run gen:types
git add src/types/generated/api.ts
```

`verify-generated-types` fails a file that still carries conflict markers, or that differs from the regenerated
output, with "stale generated api.ts" and this recipe. GitHub's server-side merge ignores `.gitattributes`, so
that gate is the backstop there.

## How to extend

When you want to consume a new backend type in the frontend:

1. Confirm the type exists in the generated file:
   ```bash
   grep 'MyNewType:' autobot-frontend/src/types/generated/api.ts
   ```
   (If it doesn't, the backend model probably isn't wired into any route's
   `response_model=` / `Body(...)` — fix the backend first.)

2. Add an ergonomic alias in `autobot-frontend/src/types/api-contract.ts`:
   ```ts
   export type MyNewType = components['schemas']['MyNewType']
   ```

3. Import it from application code:
   ```ts
   import type { MyNewType } from '@/types/api-contract'
   ```

4. If this replaces a hand-written duplicate (e.g. in
   `src/types/knowledgeBase.ts`), delete the duplicate only once all call
   sites compile with the generated type.

## What this replaces

- **Manual copying** of Python field names into TypeScript interfaces.
- **Stale comments** like `// sync manually with backend/models.py`.
- **Defensive casts** of the form `response.data as SomeLocalInterface` (the
  frontend now has the backend's actual schema, so narrow types come for free).

## What this does NOT replace (yet)

- **Dataclass models** that aren't exposed through a FastAPI route don't
  appear in `/openapi.json`. If the frontend needs them, either expose them
  via a route (preferred) or keep a hand-written type (annotate with a
  reference to the backend file).
- **Frontend-only types** (UI state, component props, route meta) stay
  hand-written — they have no backend counterpart.

## Migration plan

Issue #5209 is deliberately scoped to wiring up the pipeline plus one working
example (`CreateConnectorRequest`, `UpdateConnectorRequest`). Full migration
of all API-contract types happens in follow-up PRs:

- Expand `api-contract.ts` alias list as call sites are migrated.
- Delete hand-written duplicates in `src/types/knowledgeBase.ts` and peers
  after all callers compile with generated types.
- Track progress under the `tech-debt` label.
