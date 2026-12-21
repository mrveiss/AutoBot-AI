# Live-backend tests: what each file needs (#22997)

Files under `autobot-backend/` that import `get_test_backend_url` or `live_backend_url` from `tests/test_helpers.py`.
`live_backend_url()` skips unless `AUTOBOT_TEST_BACKEND_URL` names a listening backend and `AUTOBOT_LIVE_TESTS=1`, so
on an ordinary shard every dialing test skips. The `infra-tests` job in `ci.yml` (self-hosted trusted runs only,
#22996) starts the real backend on its own Postgres and Redis Stack containers (`scripts/ci/live_backend_serve.py`,
the Company OS end-to-end bring-up with the LLM adapter stubbed) and exports both variables, then runs the files
marked **runs** through `scripts/ci/pytest_no_skips.sh`, which fails on any skip.

Counts are from reading each file (`def test_` functions, `assert` statements, `return True/False` in them).
18 files import the helpers; `grep` over `autobot-backend/` also lists `tests/test_helpers.py` itself (19 files with
the name), which is the "19" the issue text carries.

A test that prints and returns a bool, with no `assert`, passes under pytest whatever happens (a returned value is
ignored), so a green live run of such a file proves nothing. Those files need converting to assertions before they
belong in the job; until then each is a follow-up, not a skip.

| File | tests | asserts | Dials | Needs beyond a backend URL | Status |
|---|---|---|---|---|---|
| `api/file_upload_comprehensive_test.py` | 10 | 39 | `/api/files` | A knowledge base and the security layer for 2 tests that `skipTest` when absent; a skip fails the job | **runs** |
| `services/mcp_dispatch_test.py` | 21 | 42 | nothing (mocked session; the URL only builds endpoint strings) | none | runs in the shards already |
| `backend_startup_e2e_test.py` | 1 | 1 | nothing (an import check) | none | runs in the shards already |
| `agents/security_agents_e2e_test.py` | 3 | 0 | `POST /api/workflow/execute` | scanner agents scanning loopback ports and `127.0.0.0/24` | convert to assertions |
| `api/live_workflow_e2e_test.py` | 2 | 0 (5 bool returns) | `/api/hello`, `/api/workflow/*`, `POST /api/chat` | a chat turn needs an LLM provider (the job stubs the adapter) | convert to assertions |
| `api/security_endpoints_e2e_test.py` | 1 | 0 (1 bool return) | `/api/security/*`, terminal websocket | marked `integration` (deselected in shards); boots `main.py` itself in a subprocess | convert; drop its own boot |
| `api/simple_terminal_e2e_test.py` | 2 | 1 (5 bool returns) | `/api/terminal/sessions`, terminal websocket | the internal API key (`node_proxy.internal_api_key()`) | convert; key from the job |
| `api/workflow_api_e2e_test.py` | 1 | 0 (5 bool returns) | `/api/workflow/*`, `POST /api/chat` | an LLM provider for the chat turn | convert to assertions |
| `autobot_demo_e2e_test.py` | 0 | 0 | `/api/chats/new`, `/api/chat`, `/api/workflow/*`, `/api/system/health` | a script with no collectible test | make it a test, or drop it |
| `chat_workflow/chat_workflow_e2e_test.py` | 2 | 0 | `/api/chats/new`, `/api/chat`, `/api/workflow/*` | an LLM provider | convert to assertions |
| `computer_vision/multimodal_ai_test.py` | 1 | 7 (10 bool returns) | `GET /api/system/health` (a helper) | imports `voice_processing_system`; the processor is stubbed in the test | split the helper checks from the stubbed test |
| `control_panel_test.py` | 5 | 0 (9 bool returns) | `/api/control/*` | a VNC server manager and an X server for the session tests | convert; needs a display |
| `metrics/metrics_system_e2e_test.py` | 3 | 0 | `/api/metrics/*` | none seen | convert to assertions |
| `playwright_integration_e2e_test.py` | 3 | 0 (3 bool returns) | the Playwright service, `POST /api/chat` | a browser worker, an LLM provider | convert; needs a browser service |
| `services/settings_debug_test.py` | 3 | 0 (8 bool returns) | `GET /api/settings/` | none seen | convert to assertions |
| `utils/monitoring_alerts_test.py` | 2 | 0 (4 bool returns) | `GET /api/alerts/health` | none seen (mocks other services) | convert to assertions |
| `workflow_scheduler_e2e_test.py` | 7 | 0 | `/api/scheduler/*` | none seen | convert to assertions |
| `workflow_templates/workflow_templates_e2e_test.py` | 5 | 0 | `/api/templates*` | none seen | convert to assertions |

Every "convert" row is the same defect class (a test that cannot fail), so it is one issue with these rows as its
instances, not one issue per file. `repo_tests/infra_tests_job_22996_test.py` fails when a file that imports the
helpers is missing from this table.
