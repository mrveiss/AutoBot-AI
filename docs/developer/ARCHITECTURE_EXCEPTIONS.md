# Architecture Exceptions

This document records intentional deviations from the standard AutoBot architecture.
Each entry explains what diverges, which canonical module it mirrors (where applicable),
why the exception exists, and how to keep the two in sync.

---

## Windows NPU Worker — Standalone Redis Client

**File:** `autobot-npu-worker/resources/windows-npu-worker/app/utils/redis_client.py`
**Mirrors:** `autobot_shared/redis_client.py`
**Issue:** #5438

**Reason:** The Windows NPU worker is packaged as a self-contained executable via PyInstaller.
It cannot import from `autobot_shared/` at runtime because the shared package is not bundled
with the executable. The standalone redis_client.py replicates the subset of functionality
needed by the worker.

**Sync cadence:** When `autobot_shared/redis_client.py` changes (connection parameters,
retry logic, health-check helpers), manually mirror those changes here. Reference this
document to surface the obligation.

---

## Windows NPU Worker — Standalone Background-Task Retention

**File:** `autobot-npu-worker/resources/windows-npu-worker/app/async_compat.py`
**Mirrors:** `autobot_shared/async_compat.py` (`fire_and_forget`)
**Issue:** #15642

**Reason:** Same packaging constraint as the standalone Redis client above, and established
from the packaging files rather than assumed: `installer/npu_worker.spec` runs PyInstaller's
`Analysis` over `app/npu_worker.py` with `pathex=[app]`, and `scripts/install.ps1` copies
only `app`, `config`, `gui`, `installer`, `nssm`, `scripts`, `tests` and the requirements
file. `autobot_shared/` is on none of those paths, so importing the canonical
`fire_and_forget` would ship an `ImportError` to a Windows NPU node. The mirror replicates
only what the worker needs: a module-level retention set, a done callback that releases the
reference, and a failure log — the fix #15522 defines for a discarded task launch.

**Sync cadence:** When `autobot_shared/async_compat.py`'s `fire_and_forget` changes,
manually mirror the change here. `repo_tests/background_task_retention_ratchet_test.py`
records `autobot-npu-worker/` as a proven zero, so a new discarded launch in this tree
fails there regardless of which module the retention came from.

---

## `utils/gpu_vector_search.py` — FAISS-GPU Hybrid Search Client Type

**File:** `autobot-backend/utils/gpu_vector_search.py`
**Issue:** #5800

**Pattern bypassed:** Direct use of raw chromadb client methods rather than going
through a `BaseCollection` ABC instance.

**Status:** Partially migrated. The `HybridVectorSearch` constructor and
`get_hybrid_vector_search` factory now accept a `BaseClient` (from
`knowledge.backends`) rather than `Any`. The internal call sites
(`get_or_create_collection`, `get_collection`, `list_collections`) all exist on
`BaseClient`, so any conformant adapter works.

**Why the collection call sites are NOT wrapped in `BaseCollection`:**
`HybridVectorSearch` interleaves FAISS-GPU vector search with ChromaDB document
storage in a single hybrid pipeline. The collection object returned by
`get_or_create_collection` / `get_collection` is used immediately for
`collection.add(...)`, `collection.get(...)`, `collection.query(...)`, and
`collection.count()` — all of which are defined on `BaseCollection`. The code
therefore already benefits from the abstraction at the client level; the collection
objects returned satisfy the `BaseCollection` contract and callers do not reach for
any chromadb-specific attribute.

**GPU-specific operations** (`faiss.StandardGpuResources`, `faiss.index_cpu_to_gpu`,
`faiss.index_gpu_to_cpu`) exist in `GPUVectorIndex` and are entirely independent of
the ChromaDB client. They cannot be expressed through any vector-store ABC; they
require direct FAISS C++ bindings by design.

---

## `knowledge/rag_retrieval_precision_test.py` — EphemeralClient in a Test

**File:** `autobot-backend/knowledge/rag_retrieval_precision_test.py`

**Pattern bypassed:** Direct `chromadb.EphemeralClient()` instead of `InMemoryClient`
from `knowledge.backends`.

**Status:** Intentional test exception.

**Rationale:** the child interpreter this test starts intentionally uses
`chromadb.EphemeralClient()` to exercise ChromaDB's hnswlib HNSW path. `InMemoryClient`
uses a pure-Python brute-force search that cannot replicate the HNSW recall characteristics
this benchmark measures. A swap to `InMemoryClient` would make the test meaningless.

**Also:** `POST /rag/benchmark/run` (`api/knowledge_rag.py`) opens one for the same reason.

---

## `api/skills_repos.py` — Broad `except Exception` in `sync_repo`

**File:** `autobot-backend/api/skills_repos.py` (function `sync_repo`, ~line 126)
**Issue:** #5802

**Pattern bypassed:** AutoBot convention is to catch specific exception types rather
than bare `Exception`.

**Reason:** `_sync_packages` performs a composite operation involving network I/O
(fetching from an upstream repository), git operations (clone/pull), and filesystem
writes — each of which raises a distinct exception hierarchy (`aiohttp` exceptions,
`gitpython` exceptions, `OSError` subclasses). Listing every possible type would be
fragile and would not improve error handling since all paths produce the same HTTP 502
response. The broad catch is bounded to this one call site; the exception is logged in
full and re-raised as an `HTTPException` so no information is silently swallowed.

**Grep check:** `grep -n "except Exception" autobot-backend/api/skills_repos.py`

---

## `api/skills_governance.py` — Broad `except Exception` in `detect_gap`

**File:** `autobot-backend/api/skills_governance.py` (function `detect_gap`, ~line 108)
**Issue:** #5802

**Pattern bypassed:** AutoBot convention is to catch specific exception types.

**Reason:** `SkillGenerator.generate()` makes an LLM API call that may fail through
network errors, provider-specific HTTP errors, token-limit errors, JSON decode errors,
or any exception raised inside a dynamically loaded LLM adapter. The failure mode is
non-fatal (the endpoint returns `{"success": false, ...}` rather than raising), so a
broad catch with a warning log is the correct boundary. Narrowing the catch would
either miss real failures or require enumerating every LLM adapter's private exception
classes.

**Grep check:** `grep -n "except Exception" autobot-backend/api/skills_governance.py`

---

## `api/skills_governance.py` — Broad `except Exception` in `promote_skill`

**File:** `autobot-backend/api/skills_governance.py` (function `promote_skill`, ~line 229)
**Issue:** #5802

**Pattern bypassed:** AutoBot convention is to catch specific exception types.

**Reason:** `SkillPromoter.promote()` writes files to the filesystem and may invoke
git operations to register the promoted skill. Failures can originate from
`PermissionError`, `FileExistsError`, `OSError`, `subprocess.CalledProcessError`, or
git library exceptions. All failure paths produce the same HTTP 500 response; the
exception is logged in full and re-raised as `HTTPException` so no information is
silently swallowed. Narrowing the catch would add fragility without improving
observability.

**Grep check:** `grep -n "except Exception" autobot-backend/api/skills_governance.py`

---

## `FlashAttentionV2` / `TestFlashAttentionV2` — Published Algorithm Name

**Pattern bypassed:** `py-duplicate-concept` rule flags `Enhanced*`/`Unified*`/`*V2` class names that shadow a base-name class. `FlashAttentionV2` and `TestFlashAttentionV2` match the `*V2` pattern but are intentional exceptions.

**Reason:** "FlashAttention-2" is a published algorithm (Dao et al., 2023, NeurIPS) with an established canonical name in the ML literature. The `V2` suffix identifies the specific paper/algorithm revision, not a code-organisation era marker. Renaming to `FlashAttention` would lose the version identity and make it impossible to distinguish from the original FlashAttention algorithm.

**Waiver pattern:** Any file defining `FlashAttentionV2` or `TestFlashAttentionV2` should carry an inline suppression on the class line:

```python
class FlashAttentionV2:  # canonical: ignore py-duplicate-concept — published algorithm name FlashAttention-2 (Dao et al. 2023) (#10666)
```

**Grep check:** `git grep -n "FlashAttentionV2"` should return only flash-attention implementation and test files.

---

## VNC Service Account — Real Home Directory (not `nologin`'s no-home)

**File:** `autobot-slm-backend/ansible/roles/vnc/tasks/main.yml`,
`autobot-slm-backend/ansible/roles/vnc/defaults/main.yml`
**Issue:** #14319 (shell corrected in PR #14412 review round 2)

**Pattern bypassed:** Every other per-service account on the platform
(`autobot-backend`, `autobot-ai`, `autobot-npu`, `autobot-browser`,
`autobot-tts`) is `system: true` with `shell: /usr/sbin/nologin` and no home
directory — the account exists only to own files and run one systemd unit.

**Reason — home directory only, NOT the shell:** VNC starts an interactive
desktop session and needs a real home directory (`~/.vnc/passwd`,
`~/.vnc/xstartup`, `~/.vnc/config`) to hold its state; a `nologin` account
with `create_home: false` has nowhere to put it. That is the ONLY dimension
this account deviates on. The shell field does not need to change:
`vnc-server.service.j2` starts `vncserver` through systemd's `User=`
directive, which execs the unit's `ExecStart` directly and never consults
`/etc/passwd`'s shell field, and `templates/xstartup.j2` carries its own
`#!/bin/bash` shebang, so the kernel resolves the interpreter from the
script itself when `vncserver` execs it — nothing in the VNC path needs the
account's login shell to be anything other than `nologin`. `autobot-vnc`
(the account's default name — see `vnc_user` in `defaults/main.yml`) is
therefore `system: true`, `shell: /usr/sbin/nologin`, `create_home: true` —
identical to every other per-service account except `create_home`. A
standing interactive login shell on a service account is an unnecessary
persistence foothold; `su -s /bin/bash - autobot-vnc` still works as root
for interactive debugging if that is ever needed.

**What it explicitly does NOT get:** sudo access of any kind, and the
account is validated to never be `autobot_admin` (the emergency admin
safety-net account) — see the `assert` task at the top of `tasks/main.yml`.

**Grep check:** `grep -n "vnc_user\|vnc_forbidden_user" autobot-slm-backend/ansible/roles/vnc/defaults/main.yml`

---

## Compose Prometheus Scrape Token — Generated by `secrets-init`, Not the SLM

**Files:** `docker/secrets-init.sh`, `docker/with-secrets.sh`, `docker-compose.yml` (autobot-prometheus)
**Issue:** #16375

**Pattern bypassed:** "Credentials always via the canonical secrets manager" — on a fleet
deployment the scrape token's record is the SLM `SystemSecret` (mirrored to the System vault),
delivered by the deploy roles.

**Reason:** compose runs an SLM container, but no path delivers SLM-held secrets into the other
compose containers: the SLM's deploy path is ansible over SSH to fleet nodes, which compose does
not use. The token must exist in two places at start (backend env and a file Prometheus reads),
so it is generated by `secrets-init` like the compose JWT and root key (#9905), kept in the
`autobot_secrets` volume, and never overridable by env (a one-sided override would refuse every
scrape). Compose is the local/dev topology; production is the fleet path.

**Grep check:** `grep -n "PROMETHEUS_SCRAPE_TOKEN" docker/secrets-init.sh docker/with-secrets.sh`
shows one generator and one export; no other compose file sets the variable.

---

## Service-Discovery Cache TTL — Plain Shared Constant, Not Env-Backed

**File:** `autobot_shared/service_discovery.py`
**Issue:** #14465

**Pattern bypassed:** "Cache TTL — never hard-code — module-level constant
from an env var."

**Reason:** `slm/agent/health_collector.py`'s discovery-sweep cache TTL and
`services/reconciler.py`'s restart-churn window (which must stay
comfortably larger than that TTL, or the churn signal regresses to a pulse
that misses most heartbeats) run in two DIFFERENT processes on two
DIFFERENT machines — the agent on each fleet node, the backend on the
manager host. An env var only provides a genuine single source of truth if
it is set to the identical value on every one of those machines; nothing in
either process can enforce that. A plain constant, shipped in the one
codebase both processes deploy from, cannot drift that way — changing it is
one edit that reaches every node on the next code-sync, not an env var an
operator has to remember to set identically everywhere.

**Grep check:** `grep -rn "SERVICE_DISCOVERY_TTL_S" autobot_shared/service_discovery.py autobot-slm-backend/slm/agent/health_collector.py autobot-slm-backend/services/reconciler.py` should show one definition and two importers, no second hardcoded literal.

---

## SLM → node proxy calls — not routed through the guarded fetch

**File:** `autobot_shared/node_proxy.py`
**Callers:** `autobot-slm-backend/api/voice_proxy.py`, `api/personality_proxy.py`, `api/memory_lifecycle_proxy.py`
**Issue:** #14886 (decision), #13625 (Rule 8's origin audit)

**Pattern bypassed:** Rule 8 — "outbound HTTP goes through the guarded fetch
(egress policy)". These calls use `httpx` directly, via the shared node client.

**Reason:** Rule 8's origin audit scoped `guard_egress`/`ssrf_guard` to external
connectors whose target host arrives from *customer* configuration, where a
hostile value is the threat being defended against. A control-plane → node call
has neither property: the host comes from `AUTOBOT_BACKEND_URL` or the
identity-authority base, both operator-set deployment config, and the request
body never influences it. Nothing under `autobot-slm-backend/` routed through the
guarded fetch before this change either — grepping for `guard_egress` or
`ssrf_guard` there returns zero hits. So the state was undocumented rather than
decided, which is what #14886 asked to fix. Fixing it in one proxy alone would
have created a fourth inconsistent pattern, so it is decided once, here, and
applied by every caller of the shared client.

**What keeps it safe instead:** TLS verification is on by default
(`autobot_shared/tls.py::tls_verify_enabled`, pinned by
`autobot_shared/node_proxy_test.py::test_tls_verification_is_on_by_default`), the
internal API key travels only on that verified channel, and the target host is
never taken from a request.

**Revisit when:** a node proxy's target host starts coming from anything a
request can influence — a fleet member id resolved from a request body, a
customer-supplied node URL. At that point the host is attacker-influenced and
the guarded fetch applies.

**Grep check:** `grep -rn "guard_egress\|ssrf_guard" autobot-slm-backend/` should
stay empty, or this entry needs replacing with the migration.

## SLM Recovery Page — No i18n Runtime, English-Only

**File:** `autobot-slm-backend/static/recovery.html`
**Served by:** `autobot-slm-backend/api/health.py`'s `health_router` (`GET /api/recovery`) — co-located with `frontend_bundle_status`, the probe for the exact condition this page recovers from, rather than a dedicated router (#15462 review, also keeps `main.py` under its grandfathered line-count ceiling, #14236)
**Issue:** #15462

**Pattern bypassed:** "No hardcoded UI strings — anything user-facing needs
i18n across all 11 locales."

**Reason:** This page exists because the SLM frontend's build output can be
missing or broken (#15462 — a directory holding one file, no `index.html`,
serving 403 for the whole `/slm/` tree while every service reported
healthy). The Vue i18n runtime ships as part of that same frontend bundle,
so wiring the recovery page into it would make the recovery surface depend
on the exact artifact it exists to work around — reintroducing the single
point of failure this issue is about. The page is therefore a single,
dependency-free static HTML file with inline CSS/JS: no framework, no
bundler, no build step, no CDN import, nothing that can itself fail to
build. It is served directly by the SLM backend (`FileResponse`), reachable
through `location /slm/api/` in nginx — a reverse-proxy block, not a
static-file alias, so it does not depend on `dist/` either.

**How the text is handled:** All strings are English, hand-written directly
into `recovery.html`. This is a deliberate scope limit, not an oversight —
an operator locked out of the dashboard by a broken build needs a page that
loads at all, in front of a full translation matrix for a page that exists
purely to run one action (sign in, trigger self-update).

**Revisit when:** a lightweight, dependency-free i18n mechanism exists that
does not require the frontend bundle to be servable (e.g. a tiny inline
dictionary the backend renders server-side from `Accept-Language`) — at that
point this page can adopt it without reintroducing the coupling described
above.

**Grep check:** `grep -c '<script' autobot-slm-backend/static/recovery.html`
should show the page has no `<script src=` — everything it loads is inline
in the same file, never fetched from a bundler-produced path.

---

## `task_claim` / `work_claims` — Two Redis Claim Primitives, Kept Separate

**Files:** `autobot-backend/services/task_claim.py`, `autobot_shared/coordination/work_claims.py`
**Issue:** #15957 (owner ruling, 2026-09-10)

**Pattern bypassed:** "Reuse from `autobot_shared/` — one canonical
implementation per concept; consolidate, never fork."

**Reason:** They look like one concept implemented twice — both are
owner-checked, TTL-bounded Redis claims — and they are two concepts.
`task_claim` claims **the task itself**; `work_claims` claims **the work a task
touches** (paths, kb entries, devices, projects, config). Two agents can hold
claims on different scopes while working the same task, and one agent can hold
a task while touching scopes it never claimed. Collapsing them would make the
answer to one question read as the answer to the other.

The structural reason makes an adapter worse, not merely unnecessary.
`task_claim` emits audit on every outcome of `claim_task`, `renew_claim` and
`release_claim`, including the fail-open `redis_unavailable` and `redis_error`
(the renew and release fail-open branches emitted nothing until #16217).
`work_claims` emits none and cannot: `autobot_shared` must not import
from `autobot-backend`. An adapter could not move emission down, so it would
leave a backend-side wrapper still owning audit, signatures and tests — the same
constraint that already put `services/claim_yield.py` (#15948) in the backend
package rather than beside the primitive it extends.

The Lua an adapter could unify is smaller than it looks. Measured 2026-09-10 as
non-blank lines: `task_claim` has 10 (release 5, renew 5); `work_claims`'
matching release and renew scripts have 12 (4 and 8). Its 35-line acquire script
has no counterpart, because `claim_task` uses a plain `SET NX EX`. About ten
lines a side is not worth a migration across a live double-pickup guard.

*Correction recorded rather than silently edited:* the analysis this ruling was
made on said "every outcome" is audited, counted 8 emission sites, and put the
shared Lua at "roughly 40 lines". Measured, there are 5 emission sites, the
fail-open branches above are unaudited, and the comparable Lua is about ten
lines a side. Both corrections strengthen the decision rather than weaken it.
#16217 has since audited those four fail-open branches, so there are now 9.

**How the split is enforced:** `task` is a **reserved** kind in `work_claims`,
not merely an absent one. Absent produced "unknown scope kind" — the same
answer a typo gets — so a caller reaching for `task:` could not tell a decision
from a gap. `RESERVED_KINDS` now refuses it with the reason and the destination,
through `_require_kind`, which every entry point that names a kind calls —
`Scope.parse`, `list_claims`, and `branch_stewardship.prune_closed_branches` — so they cannot
drift apart. `RESERVED_KINDS` is a read-only mapping, as `VALID_KINDS` beside it
is a `frozenset`, so no caller can un-reserve a kind at runtime. Both module
docstrings state the split.

**Revisit when:** `autobot_shared` gains an audit sink that does not import
from `autobot-backend`. That removes the structural half of this reason; the
conceptual half (task identity vs work scope) would still need arguing on its
own merits.

**Grep check:** `grep -n '"task"' autobot_shared/coordination/work_claims.py`
should show `task` only as a `RESERVED_KINDS` key, never inside `VALID_KINDS`;
`grep -c 'from services' autobot_shared/coordination/work_claims.py` should be
`0`.

---

## `utils/ollama_connection_pool.py` — Superseded, Kept In-Tree Pending Removal

**File:** `autobot-backend/utils/ollama_connection_pool.py`
**Superseded by:** `autobot-backend/llm_shared/base_provider.py` (`BaseProvider._concurrency_semaphore`),
`autobot_shared/http_client_manager.py` (`HTTPClientManager`)
**Issue:** #16527

**Reason:** `OllamaConnectionPool` bundled two concerns — bounding concurrent
Ollama requests (`asyncio.Semaphore` + queue/stats) and pooling the underlying
HTTP connections — behind its own `acquire_connection()`. Both are now owned
canonically elsewhere: `HTTPClientManager` already pools TCP connections for
every outbound call via one `aiohttp.TCPConnector` (`acquire_connection()`
itself borrows from it through `tracked_session()`, so the pool never owned
its own connections), and `BaseProvider.__init__` now creates a per-provider
`asyncio.Semaphore` sized from `LLMSettings.max_concurrent_requests`, which
bounds Ollama's in-flight requests automatically since `OllamaProvider`
subclasses `BaseProvider`. The pool's only caller, `llm_shared/adapters/
ollama_adapter.py::OllamaAdapter`, is registered for diagnostics
(`api/adapters.py`: `list_adapters`, `test_adapter_environment`,
`probe_adapters`, `pull_model`) and never sits on the live chat/stream path —
`services/llm_service.py` calls `OllamaProvider.chat_completion()` directly
through the registry, so wiring the pool into the adapter would not have
bounded anything real. Retiring it is explicitly the fix here, not a unilateral
deletion: it is marked superseded in its module docstring rather than removed,
pending a dedicated removal PR once the new semaphore has run in production.

**Revisit when:** the new per-provider semaphore has been running in
production long enough to trust, at which point `utils/ollama_connection_pool.py`
and `utils/ollama_connection_pool_test.py` can be deleted outright — tracked
in #16539.

**Grep check:** `grep -rln "OllamaConnectionPool\|get_ollama_pool" autobot-backend/ | grep -v ollama_connection_pool` should show only `llm_shared/adapters/ollama_adapter_test.py` or nothing — no new production caller should appear without updating this entry.

## Per-Service `User`, `Organization`, `UserService` and `OrganizationService` Bindings

**Files:** `autobot-backend/user_management/models/{user,organization}.py`, `autobot-slm-backend/user_management/models/{user,organization}.py`, `autobot-backend/user_management/services/user_service.py`, `autobot-slm-backend/user_management/services/user_service.py`, `autobot-backend/user_management/services/organization_service.py`, `autobot-slm-backend/user_management/services/organization_service.py`
**Shared core:** `autobot_shared/user_management/models/user.py` (`UserCore`), `autobot_shared/user_management/user_service*.py` and `autobot_shared/user_management/organization_service.py` (`OrganizationService`, abstract: raises `TypeError` when `organization_model`/`user_model` are unbound)
**Issues:** #12647, #15068, #17312 (symbol-fork ratchet), #18449

**Pattern bypassed:** "One definition per concept" as measured by `repo_tests/symbol_fork_baseline.json`.

**Reason:** these names are NOT second implementations. The behaviour has exactly one
definition in `autobot_shared`; each service keeps a thin binding that must be a concrete,
separately mapped class: the two services attach different SQLAlchemy relationships and
columns (backend: activity tracking and Company OS columns; SLM: none) and register in different
mapper registries, so one shared mapped class would break `configure_mappers()` on one side.
`UserService` bindings only set `user_model` and, in the backend, two hooks. Each service's
`OrganizationService` only binds its own concrete `Organization` and `User` mappings (two
ClassVars); the behaviour has one definition in `autobot_shared`. Same registry-per-service
constraint as `User`/`Organization`. Since the detector now counts a same-name subclass of a
shared definition as a binding (#17312), `UserService` and `OrganizationService` no longer
appear in `symbol_fork_baseline.json`; `User` and `Organization` do and stay, because they
subclass `UserCore`/a differently named core, not a same-name shared class.
`repo_tests/one_user_service_15068_test.py` pins that shape by behaviour: a class carrying the
account-handling methods anywhere else is a failure whatever it is called.

**Revisit when:** the two services share one SQLAlchemy registry, or the detector learns to
treat a subclass of a differently named shared core (`UserCore`) as a binding. (Its same-name
subclass half landed in #17312.)

**Grep check:** `grep -rn "^class \(User\|Organization\|UserService\|OrganizationService\)\b" autobot-backend/user_management autobot-slm-backend/user_management autobot_shared/user_management` should list `UserService` and `OrganizationService` in `autobot_shared` plus one `UserService`, `OrganizationService`, `User` and `Organization` subclass binding per service.

## SLM Admin `Base` and Shared User-Management `Base`

**Files:** `autobot-slm-backend/models/database.py` (`Base`), `autobot_shared/user_management/models/base.py` (`Base`, re-exported by both services' `user_management/models/base.py`)
**Issues:** #1878, #10862 (tablename collision guard), #17312 (symbol-fork ratchet)

**Pattern bypassed:** "One definition per concept" as measured by `repo_tests/symbol_fork_baseline.json`.

**Reason:** the two `Base` classes own different metadata registries bound to different PostgreSQL databases (`slm` and `slm_users`). `main.py` creates each registry's tables on its own engine. One shared `Base` would put both databases' tables in one metadata (each `create_all` would create the other database's tables) and would add the shared Base's `created_at`/`updated_at` columns to SLM tables that declare their own (a schema change). The shared `Base` is already the single definition for the backend and the SLM user-management side. `check_tablename_collisions` polices the split. `Base` stays in `symbol_fork_baseline.json`, as `User` and `Organization` do.

**Revisit when:** the SLM admin models and user-management models move to one database, at which point `INTENTIONALLY_SHARED_TABLENAMES` ("roles") must also be resolved.

**Grep check:** `grep -rn "^class Base(" autobot-slm-backend autobot_shared` should show exactly `models/database.py` and `user_management/models/base.py`.

## `config/loader.py` — Stdlib `logging`, Own YAML Read (not `load_config_file`)

**File:** `autobot-backend/config/loader.py` (`load_yaml_config`)
**Shared authority it does not use:** `autobot_shared/config_file_loading.py` (`load_config_file`)
**Issue:** #17855

**Reason:** `config/loader.py` is on the logging-manager initialisation path: it
uses stdlib `logging` on purpose so that loading configuration cannot deadlock
waiting on a logger that itself needs configuration (the GH#7765 pattern noted
at the top of the module). `load_config_file` imports
`autobot_shared.logging_manager`, so adopting it here would reintroduce exactly
that cycle. The other YAML config loaders in #17855 row 8 have no such
constraint and were migrated. This loader never writes defaults back to disk, so
the behaviour the shared loader exists to guarantee is already met; what it
lacks is the loaded-versus-defaults distinction (`LoadedConfig.source`).

**Revisit when:** `load_config_file` (or a logging-free core of it) no longer
imports `logging_manager`, at which point `load_yaml_config` should delegate to
it and this entry be removed.

**Grep check:** `grep -n "logging_manager" autobot_shared/config_file_loading.py` — if empty, this exception is obsolete.

---

## Boolean flags read without `env_utils`

**Shared authority not used:** `autobot_shared/env_utils.py` (`env_flag`, `truthy`, `parse_flag_or_default`)
**Issue:** #17855

| File and symbol | Reason |
|---|---|
| `autobot-infrastructure/autobot-npu-worker/docker/npu_inference_server.py` (TLS switch) | the image has no `autobot_shared` |
| `autobot-infrastructure/shared/docker/ai-stack/ai_api_server.py` (TLS switch) | the image has no `autobot_shared` |
| `autobot-npu-worker/resources/windows-npu-worker/app/npu_worker.py` (`ALLOW_MOCK_INFERENCE`, TLS switch) | the standalone worker has no `autobot_shared` on disk |
| `autobot-slm-backend/ansible/roles/tts-worker/files/tts_device.py` (`card_refusal`) | deployed beside the speech worker on its node, which has no `autobot_shared` |
| `autobot-slm-backend/venv_provenance.py` (`allow_unverified_removal`) | runs on its own on nodes where `autobot_shared` may not import |
| `autobot-slm-backend/services/pending_role_provisioning.py` | copies Ansible's own boolean rules, which decide what the playbook does |
| `autobot_shared/chat_model_context.py` (`chat_num_gpu`) | not a flag: the value is a number or the word `off` |
| `autobot_shared/paths.py` (`_refuse_a_foreign_checkout`) | a test-fixture marker that only the exact value `1` opens; more spellings would widen it |

The first four rows accept only `true` (any case), so `1`, `yes` and `on` leave the switch off.

**Revisit when:** those images, the Windows worker or the speech node ship `autobot_shared`.

**Grep check:** `grep -n "autobot_shared" autobot-infrastructure/autobot-npu-worker/docker/npu_inference_server.py` — an
import there means the first row is obsolete. `repo_tests/one_shared_authority_callers_17855_test.py` fails on a new
in-place parser in the backend, SLM backend and `autobot_shared`.

---

## NPU worker image states `NPU_WORKER_PORT` itself

**Shared authority not used:** `autobot_shared/env_registry_npu.py` (`NPU_WORKER_PORT`)
**Issue:** #18094

| File and variable | Reason |
|---|---|
| `autobot-infrastructure/autobot-npu-worker/docker/npu_inference_server.py` (`NPU_WORKER_PORT`) | the image has no `autobot_shared` |
| `autobot-infrastructure/autobot-npu-worker/docker/npu_worker_main.py` (`NPU_WORKER_PORT`) | the image has no `autobot_shared` |

Both literals are held to the registry default by `check_env_forks` and by the port pins in
`repo_tests/_service_port_data.py`.

**Revisit when:** the image ships `autobot_shared`.

**Grep check:** `grep -rn "^from autobot_shared" autobot-infrastructure/autobot-npu-worker/docker` — a match means this entry is obsolete.

---

## Limiters kept beside `autobot_shared.rate_limiter.RateLimiter`

**Issue:** #17855

The modules listed in `DISTINCT_CONCEPTS` in `repo_tests/one_rate_limiter_18087_test.py` are recorded there. The two
below have none of the shapes that guard looks for.

| File and symbol | Reason |
|---|---|
| `autobot-backend/middleware/service_auth_enforcement.py` (`_is_rate_limited`) | counts failed authentications only, in a synchronous helper of the middleware |
| `autobot-backend/modern_ai_integration.py` (`_check_rate_limit`) | spaces calls to one provider by a minimum interval and waits; a window limiter admits a burst and then refuses |

**Revisit when:** either one needs a window shared with another caller.

**Grep check:** `grep -rn "_failed_auth_tracker" autobot-backend/middleware` — no match means the first row is obsolete.

---

## Retry and token counting kept beside the shared authority

**Issue:** #17855

| File and symbol | Shared authority not used | Reason |
|---|---|---|
| `autobot-backend/llm_shared/optimization/rate_limiter.py` (`RateLimitHandler.execute_with_retry`) | the retry loop of `autobot_shared/retry_mechanism.py` | the delay comes from the server's `retry-after` on each error and whether to retry from the response status; `RetryPolicy` takes exception types and computes the delay from the attempt number only. Its delay curve is the shared one |
| `autobot_shared/backoff.py` (`exponential_backoff_delay`) | `RetryMechanism.calculate_delay` | `retry_mechanism` imports `ssot_constants`, which re-exports this function, so delegating would be an import cycle |
| `autobot-backend/utils/token_budget_chunking.py` (word count) | `token_count.estimate_fast` (the #13694 CJK fix) | `max_tokens` was tuned in words; counting characters would move every chunk boundary. A CJK run still counts as one word |
| `autobot-backend/knowledge/connectors/base.py` (`AbstractConnector.fetch_with_retry`) | the retry loop of `autobot_shared/retry_mechanism.py` | each connector decides per error through `should_retry(exc)` and sets each delay through `backoff_time(attempt)`, both open to override (none overrides them today); `RetryPolicy` takes exception types and computes the delay from its strategy. The shared loop would also log an error when the tries run out and a warning for an error it does not retry |

**Revisit when:** `RetryPolicy` accepts a per-error delay and a retry predicate, `ssot_constants` drops the re-export, or stored chunks are rebuilt.

**Grep check:** `grep -rn "retry_after" autobot_shared/retry_mechanism.py` — a match means the first row may be obsolete.

---

## Memory graph vs knowledge-base visibility — two models on purpose

**Files:** `autobot-backend/autobot_memory_graph/owner_scope.py`, `autobot-backend/knowledge/search_filters.py`
**Issue:** #18825

**Reason:** the two stores answer different questions with the same words, so one predicate would be wrong for one of them.

| Word | Memory graph (`owner_scope.py`) | Knowledge base (`search_filters.py`) |
|---|---|---|
| owner | `owner_user_id`; a read sees only its own entities | `owner_id`; one input among several to `check_access` |
| org | the owner's own entities inside an org context (org narrows, never grants) | `organization` visibility grants every member of the org, whoever owns the fact |
| shared | `__shared__` owner: readable by every signed-in user | `shared` visibility: readable only by the users named in the fact's share list |
| system | `__system__` owner: readable by NO scoped read, only `UNSCOPED_ALL_USERS` | `system` visibility: readable by every signed-in user, and grounds every signed-in user's chat |
| admin | no bypass | explicit read APIs may pass `is_admin`; chat grounding never does |
| group / access level | not modelled | `group` membership and `access_level` grant reads |

The graph is a RediSearch TAG filter plus a pure-Python predicate over two stamped fields. The KB decision needs
ownership-manager lookups (share lists, group membership). Sharing the predicate would either give graph entities a share list
and groups they do not have, or flip `system` in one store. Sharing only the constants would hide that `shared` and `system`
mean opposite things in the two places, so the graph names stay `__shared__` / `__system__` (reserved owner ids that no real
user id can take) and the KB's stay lower-case visibility values.

**Revisit when:** the graph gains sharing between users or groups; then reuse the KB's `check_access` rather than growing
a third model in `owner_scope.py`.

**Grep check:** `grep -n "OWNER_USER_FIELD\|SHARED_OWNER_ID" autobot-backend/autobot_memory_graph/owner_scope.py` -- if
`owner_scope.py` ever imports from `knowledge/search_filters.py`, this exception is obsolete.

## Monitoring Role — FHS `/etc` and `/var` Service Paths

**Files:** `autobot-slm-backend/ansible/roles/monitoring/defaults/main.yml`
**Canonical it does not use:** `autobot.base_dir` (the one install root, #18880)
**Issue:** #18556

**Reason:** `alertmanager_config_dir`, `alertmanager_data_dir`, `prometheus_config_dir`
and `prometheus_data_dir` (also `grafana_data_dir`) are `/etc/<svc>` and `/var/lib/<svc>`
paths. These are the FHS locations for host-wide configuration and variable state, the
paths the upstream packages and their systemd units use, and operators and backup tooling
look for them there. Only the install directories (binaries) live under the install root,
derived as `{{ autobot.base_dir | dirname }}/<svc>`.

**Revisit when:** the platform decides to relocate service state under the install root.

**Grep check:** `grep -n "_config_dir\|_data_dir" autobot-slm-backend/ansible/roles/monitoring/defaults/main.yml` -- if no `/etc` or `/var` literal remains, this exception is obsolete.

## Compose Postgres Variables — Same Concept, Compose's Own Values

**Files:** `docker-compose.yml`, `autobot_shared/postgres_identity.py`
**Canonical it does not use:** the fleet values of `AUTOBOT_POSTGRES_USER` and `SLM_DB_NAME`
**Issue:** #19408

**Reason:** Each name means one concept everywhere: `AUTOBOT_POSTGRES_USER` is the login role
on the user-management database, and `SLM_DB_NAME` is the SLM control-plane database. Only
the values differ. The postgres image creates one role, so compose uses the owner role
(`COMPOSE_OWNER_ROLE`) where a fleet host has `autobot_app`, and keeps its existing database
(`COMPOSE_SLM_DB_NAME`) where a fleet host has `slm`. Renaming either would move existing
compose volumes. The compose SLM defaults to that owner role too; a non-default
`SLM_POSTGRES_USER` must already exist, because compose creates only the owner role.

**Enforced by:** `COMPOSE_KEY_VALUES` in `repo_tests/postgres_identity_one_source_19320_test.py`
allows these values in compose files only.

---

## Infra Files That Look Alike and Stay Separate

**Issue:** #18558

The audit behind #18558 listed these next to two real copies, which now have one home each: the
CI config fixture (`.github/actions/setup-python-suite/ci-config.yaml`) and the credential
registration (`_shared/tasks/register_node_credentials.yml`).

| Files | Measured on `a975fe87ad` | Why they stay separate |
|---|---|---|
| Workflow `concurrency:` blocks | 62 workflows, 55 of them 3 lines | GitHub Actions has no way to include a workflow-level `concurrency:` key. |
| Jobs with their own `setup-python` | 13 workflows call it directly, 4 use `setup-python-suite`; 6 of the 13 install `requirements-ci.txt` | That action builds the test venv, its cache and the system packages, and does not put the venv on `PATH`. These jobs install on the runner's Python, some add packages or tolerate a failed install, so moving them would change what they run on. |
| `docker/backend/Dockerfile`, `docker/slm/Dockerfile` | 183 and 103 lines | They share a `FROM`, but their package lists, requirement filters and health checks differ. A base image would need its own build and publish step. |

**Keep in sync:** nothing. If two of these come to differ only by a name, extract them and drop the row.

---

## NPU Worker Pairing — Backend Resource, Not the SLM Node Registry

**File:** `autobot-backend/api/npu_workers.py` (`/api/npu/workers*`)
**Diverges from:** one fleet inventory in SLM `/api/nodes`
**Issue:** #18735

**Reason:** The SLM is the control plane for all services, so it sees and controls NPU workers, but
through the backend's existing routes. Pairing and credentials stay in the backend, because moving
them would change the worker credential flow and need redirects for installed workers. Maintainer
decision on the split; the control work is #20625.

**Sync cadence:** None; the SLM calls these routes and keeps no copy of the worker records. Reopen
this decision if the SLM needs to hold NPU worker credentials itself.

---

## SLM First Admin Password Hash Crosses to the Main Backend

**File:** `autobot-slm-backend/api/first_admin_internal.py` (`GET /api/internal/first-admin`)
**Consumer:** `autobot-backend/user_management/services/person_link_service.py`
**Diverges from:** the rule that no `response_model` carries a stored credential (#17865)
**Issue:** #10200, PR #20607

**What crosses:** the first SLM admin's password hash (`password_hash`), SLM to main backend, so that
person keeps their password when the main app is installed and links them.

**Reason:** maintainer ruling, https://github.com/mrveiss/AutoBot-AI/pull/20607#issuecomment-6689286310,
matching the shared-users decision on #10200. The guard records it as a deliberate waiver in
`repo_tests/no_secret_in_response_model_baseline_17865.py` (`_WAIVED`, keyed to this one route).

**Constraint:** the route is reachable only with the internal service key. It is mounted on the
unauthenticated health router, so the handler's own `verify_internal_api_key` check is the only gate
and no user token, whatever its role, can substitute (`autobot-slm-backend/tests/api/test_first_admin_internal.py`
asserts no key, a user token without the key, and a wrong key are refused, and the valid key succeeds).
The hash is read once at first start and is never logged.

**Second barrier:** every public nginx edge that proxies `/api` denies `/api/internal/` with a `location ^~` 404,
so a browser session cannot reach the route even with the key injected (#20046; every file is discovered and
checked by `repo_tests/internal_paths_denied_at_edge_20046_test.py`, which also pins this route under the denied
prefix). The SLM vhost templates are already among the files it reads and all carry the deny.

**Review trigger:** reopen this if the route gains any non-internal caller, if the hash is read or
logged anywhere beyond that one first-start link, or if the shared-users decision on #10200 changes.

---

## SLM API-Key Route Scoping — No Route Is Called With a User API Key

**File:** `autobot-slm-backend/services/auth.py` (`get_api_key_user`, `require_key_permission`)
**Diverges from:** the expectation that every dependency in the auth module has a production route behind it
**Issue:** #20534, #16294

**Reason:** maintainer decision (2026-11-17): no SLM route is called with a user API key, so none is
scoped to one. Keys are created, stored, listed and revoked; they are not yet a way to call the SLM.
`require_key_permission` is the mechanism, proved on a test route
(`autobot-slm-backend/tests/api/test_api_key_route_scope_16040.py`). Which routes accept a key is
the open product decision on #16294.

**Baseline:** the two `declared:` entries (`get_api_key_user`, `require_key_permission`) in
`repo_tests/unconnected_code_baseline.txt` stay as the record of this decision; the baseline is
shrink-only and a declared entry is true only while its referencing files are exactly the live ones
(`repo_tests/unconnected_code_gate_20512_test.py`, `test_declared_entries_describe_the_live_references`).

**Review trigger:** when #16294 names a route that accepts a user API key, that route uses
`require_key_permission` with a test, and both `declared:` baseline lines are deleted in the same PR.

---

## Collection Delete Lease — Residual Windows in `delete_if_empty`

**File:** `autobot-backend/utils/leased_chroma.py` (`delete_if_empty`)
**Issue:** #20992 (PR #21835)

**Reason:** Chroma has no conditional delete, so "delete only if empty" is a count followed by
`delete_collection`, guarded by a per-collection lease. Two windows stay open on purpose, and only
empty collections are ever deleted:

- Writers fail open when they cannot reach Redis, so a writer without a lease can race a delete that
  holds the exclusive delete lease. This needs a Redis partition between the writer and the deleter.
- A stall longer than `DELETE_LEASE_TTL_S` between the emptiness count and `delete_collection` lets
  the lease lapse, so a write can land before the delete runs.

Writers stay fail-open by design (#20992): a Redis outage must not stop ingestion. The owner
accepted both windows on 2026-11-21.

**Sync cadence:** None. Revisit only if Chroma gains a conditional delete or writers stop being
fail-open.

---

## SLM API Timeout — `VITE_SLM_API_TIMEOUT_MS` Declared in Both Frontends

**Files:** `autobot-frontend/src/utils/slmClient.ts` (`DEFAULT_TIMEOUT_MS`, line 35),
`autobot-slm-frontend/src/utils/ApiClient.ts` (`DEFAULT_TIMEOUT_MS`, line 49)
**Diverges from:** one shared declaration of the setting
**Issue:** #21810

**Reason:** ADR-012 (`docs/adr/012-slm-first-and-separate.md`) keeps the SLM a separate application,
built and deployed on its own with no runtime config shared with the main app. Each frontend therefore
reads `VITE_SLM_API_TIMEOUT_MS` through its own `getEnvPositiveInt` call, both defaulting to 30 s. Both
requests go to the SLM API, so the two budgets are the same concept. Owner decision 2026-11-21: record
the duplicate here rather than move it to a shared home.

**Sync cadence:** continuous, enforced by test: both defaults stay equal. `repo_tests/slm_api_timeout_default_in_sync_21810_test.py`
reads both files and fails when the two defaults differ or when either site stops reading the variable.

**Review trigger:** ADR-012 changes so the two frontends share a build-time config package.

**Grep check:** `git grep -n 'getEnvPositiveInt.*VITE_SLM_API_TIMEOUT_MS' -- '*.ts'` returns exactly the two read sites above.

---

## SQL Column Default for the SSH Port (`DEFAULT 22`)

**File:** `autobot-slm-backend/database/schemas/infrastructure_management_schema.sql` (line 40, `ssh_port INTEGER DEFAULT 22`)
**Mirrors:** `autobot_shared/ssot_ssh.py` (`DEFAULT_SSH_PORT`)
**Diverges from:** one home for the SSH port default, read from the SSOT by every code path
**Issue:** #22391

**Reason:** There is no code path from SQL DDL to the Python SSOT. The schema file is plain SQL applied by
the database, so it cannot import `DEFAULT_SSH_PORT`; the literal is a mirrored copy. It is the only SQL
site carrying the value. The Python sites import the SSOT, and the TypeScript sites read it through the
generated `ssotConstants.ts`.

**Sync cadence:** the literal must equal `DEFAULT_SSH_PORT`. When the SSOT value changes, change this line
in the same PR.

**Removal condition:** either (1) a schema generator or migration emits the DDL from
`autobot_shared.ssot_ssh`, the way `gen_frontend_constants.py` emits the TypeScript constants, or (2) the
column default is dropped so the API default (`effective_ssh_port`) is the only default applied. The entry
is then deleted.

**Grep check:** `git grep -n 'DEFAULT 22\b' -- '*.sql'` returns only the line above.

---

## Chat Import — Two Accepted Existence Signals

**File:** `autobot-backend/services/conversation_export.py` (`_recorded_owner`, `_ownerless_refusal`)
**Mirrors:** `autobot-backend/security/session_posture.py` (`deny_unreadable_owner`)
**Diverges from:** #21731, where a free id and a foreign id answer an import identically (no existence oracle)
**Issue:** #21766

Two residual signals remain after #21731. Neither is closed, because each follows a decision that outranks
the oracle.

1. **Unreadable owner answers 403 while a free id answers 200.**
   - *Observable:* the import of an existing session whose stored owner cannot be read is refused by
     `_recorded_owner` (via `deny_unreadable_owner`).
   - *Who can observe it:* any authenticated importer, but only for a session whose owner record is damaged.
   - *Kept by:* #14033, an owner that cannot be read fails closed and is never treated as "unowned".
   - *Why accepted:* answering like a free id would let the import write into a session whose owner is
     unknown. A damaged record is a defect to repair, not a state to hide.

2. **Admin over an ownerless existing session answers a conflict while a free id succeeds.**
   - *Observable:* `_ownerless_refusal` returns the conflict result for an existing session with no owner.
   - *Who can observe it:* an admin only; a non-admin importer gets a fresh id like any foreign id.
   - *Kept by:* #17038, owners are assigned only through the human approval queue, so an import never claims one.
   - *Why accepted:* the admin role already reads session existence; the refusal protects the approval rule.

**Removal condition:** the owner record is repaired or assigned through the approval queue (signal 1 and 2
disappear for that session), or an owner-recovery path replaces the fail-closed refusal. A change to either
function is checked against this entry.

**Grep check:** `git grep -n 'deny_unreadable_owner\|_ownerless_refusal' -- autobot-backend/services/conversation_export.py`

---

## Root pytest plugins — stdlib logging

**File:** root `pytest_plugins` modules named in `conftest.py` (e.g. `repo_tests/worker_rss_report.py`)
**Diverges from:** `autobot_shared.logging_manager.get_logger` ([`CLAUDE_RULES.md`](CLAUDE_RULES.md), Rule 3)
**Issue:** #23021

**Reason:** `get_logger` lazily imports `config`. Under `pytest.ini`'s `pythonpath` that name resolves to the
backend package, binding it (and `services`/`models`/`api`) before the SLM backend conftest installs its own.
That conftest then sees them present and the suite runs against the wrong packages. Root plugins therefore use
`logging.getLogger(__name__)`. The exception covers root `pytest_plugins` modules only; all other backend code
keeps `get_logger`.

**Grep check:** `repo_tests/root_plugins_bind_no_backend_package_test.py` imports every root plugin in a fresh
interpreter and fails naming any that binds a backend package.

---

## Direct Redis Clients — the Recorded Exceptions

**Mirrors:** `autobot_shared/redis_client.py`
**Issue:** #18553

The per-file site counts are pinned in `repo_tests/redis_direct_constructor_baseline_18553.py`. The Windows
NPU worker, also listed there, has its own entry above.

| File | Why it builds its own client |
|------|------------------------------|
| `autobot-slm-backend/ansible/inventory/dynamic/generate_inventory.py` | The Ansible dynamic inventory runs under Ansible's interpreter without `autobot_shared` (#1086) |
| `autobot-slm-backend/ansible/deploy-hybrid.sh` | Python embedded in a deploy script (`python3 -c`) that cannot import app code (#1086) |
| `autobot-slm-backend/ansible/deploy-native.sh` | The same as `deploy-hybrid.sh` |
| `autobot-infrastructure/shared/scripts/security/mtls-migrate.py` | Probes the plain and the TLS port during the mTLS migration; the canonical client takes no port or certificate |
| `autobot-infrastructure/shared/scripts/validate-native-deployment.py` | Validates a deployment from outside the app and must stay independent of the code under test; it connects to the host and port being checked, which the canonical client does not take |

**Libraries that build their own client from a URL.** The lint does not see these. Its docstring names
LangGraph's checkpointer and Celery broker URLs; the vector stores are the same case but are not named there.

- LangGraph's `AsyncRedisSaver` takes a URL, not a client (`autobot-backend/chat_workflow/checkpointer_connection.py`,
  #18953).
- Celery takes broker and result-backend URLs (`autobot-backend/celery_app.py`).
- The LlamaIndex and LangChain Redis vector stores are given a URL in the analysis scripts
  `redis_final_analysis.py` and `test_redis_comparison.py`. These analysis scripts do not support TLS client
  certificates.

**Sync cadence:** a change to how `autobot_shared/redis_client.py` authenticates or uses TLS must be checked
against each client above.

**Grep check:** `repo_tests/redis_direct_constructor_18553_test.py` fails on a new or a removed direct
construction.
