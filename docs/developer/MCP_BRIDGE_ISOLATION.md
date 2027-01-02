# MCP Bridge Process/Container Isolation

**Issue:** [#3229](https://github.com/mrveiss/AutoBot-AI/issues/3229)
**Author:** mrveiss
**Status:** shipped

## Problem

AutoBot MCP bridges ran as in-process FastAPI routers sharing the backend
event loop.  A blocking call, unhandled exception, or memory spike in one
bridge could stall or crash the entire backend.

## Architecture

    dispatcher (MCPDispatcher._call_bridge)
         |
         v
    IsolatedBridgeRegistry.get_or_create(bridge)
         |
         +--> IsolationMode.INPROCESS  -> existing HTTP path
         |
         +--> IsolationMode.SUBPROCESS -> IsolatedBridgeClient
         |          |
         |          v
         |    worker_entrypoint.py <bridge>
         |    (rlimits: AS, NOFILE, CPU per request)
         |    JSON-RPC over stdio
         |
         +--> IsolationMode.CONTAINER  -> docker/mcp-bridges.yml
                    (cgroup limits + seccomp + read-only root)

### Components

| File | Role |
|---|---|
| `autobot-backend/services/mcp_isolation_config.py` | Policy resolver (mode + limits from env) |
| `autobot-backend/services/mcp_isolated_runtime.py` | Subprocess client, registry, circuit breaker |
| `autobot-backend/services/mcp_bridge_workers/worker_entrypoint.py` | Child process: applies rlimits, serves JSON-RPC |
| `autobot-slm-backend/ansible/roles/backend/templates/autobot-mcp-bridge@.service.j2` | Optional systemd unit with hardening |
| `docker/mcp-bridges.yml` | Optional docker-compose overlay with cgroup limits |

## Default Policy

`filesystem_mcp`, `browser_mcp` and `vnc_mcp` run in a worker process by default, without any setting.
`knowledge_mcp`, `sequential_thinking_mcp` and `structured_thinking_mcp` run in the backend process. Every other
bridge follows `MCP_ISOLATION_MODE`. `http_client_mcp` always runs in the backend process.

| Bridge | Mode | Rationale |
|---|---|---|
| filesystem_mcp | subprocess | file I/O + path traversal risk |
| browser_mcp    | subprocess | external processes + network |
| vnc_mcp        | subprocess | network I/O |
| knowledge_mcp  | inprocess  | pure in-memory + ChromaDB client |
| sequential_thinking_mcp | inprocess | pure computation |
| structured_thinking_mcp | inprocess | pure computation |
| (others)       | global default | follows `MCP_ISOLATION_MODE` |

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `MCP_ISOLATION_MODE` | `inprocess` | Global fallback when bridge has no explicit category |
| `MCP_ISOLATION_MODE_<BRIDGE>` | - | Per-bridge override (bridge name upper-cased) |
| `MCP_BRIDGE_CPU_LIMIT` | `30` | CPU seconds a worker may use per request (RLIMIT_CPU, renewed before each) |
| `MCP_BRIDGE_EXTERNAL_CPU_LIMIT` | `3600` | CPU seconds an external MCP server's process may use over its life |
| `MCP_BRIDGE_MEM_LIMIT_MB` | `512` | Default address-space cap per worker (RLIMIT_AS) |
| `MCP_BRIDGE_NOFILE_LIMIT` | `256` | Default open-file cap per worker (RLIMIT_NOFILE) |
| `MCP_BRIDGE_RESTART_MAX` | `5` | Worker restarts within the fault window before the circuit breaker trips |
| `AUTOBOT_MCP_CALL_CONTEXT_TIMEOUT_S` | `15` | Time the backend has to read what goes with a call; then the call is sent without it |
| `AUTOBOT_MCP_ISOLATED_FAULT_WINDOW_S` | `600` | Faults further apart than this do not add up; a tripped bridge is tried again after it |
| `AUTOBOT_MCP_ISOLATED_START_ALLOWANCE_S` | `60` | Extra wall time for a fresh worker's first request |
| `AUTOBOT_MCP_ISOLATED_STOP_GRACE_S` | `3` | Seconds a stopping worker gets before SIGKILL |

Per-bridge overrides: `MCP_BRIDGE_CPU_LIMIT_BROWSER_MCP=60`, etc.

Bridge workers get no process limit (RLIMIT_NPROC): it counts every process and thread of the user, across
containers without a user namespace, so a count taken by the worker can fall short and stop it from starting
a thread. An external MCP server's command (`skills/sync/mcp_transport.py`) gets one: what its user runs at
spawn plus 256, at least 64. Each request has a wall-time limit.

## Content check on server text

What an MCP server sends (tool results, error text, resources, prompts, notifications, and the names, descriptions
and parameter schemas of its tools) passes the content firewall before it reaches a model. So does what a skill's own
server sends (`skills/mcp_process.py`). Each entry of a listing (tool, resource or prompt) is checked on its own, and
one that does not pass is left out; the caller gets how many were (`left_out`, and `tools_left_out` in the details of
a skill's validation), not their text. `AUTOBOT_MCP_SCREEN_MAX_CHARS` (default `200000`) is the most text of one
answer or definition that is checked: longer text, such as a large file or screenshot, is withheld whole with a
notice that names the size and the limit.
The count is of the characters in the strings. The detector reads up to about four times that for long multiline
text, so a full 200,000 takes from a few seconds to about ten of one core (HTML, loaded host), off the event loop.

The check has one rule for the project's own text, read by AutoBot's own file and git tools, and one for everything
else. In a file, a diff or a log of the project, shell syntax, commands, page scripts and labels such as `user:` are
content, and only text that addresses the model is withheld (`TextMode.SOURCE`; the patterns are grouped where they
are defined, `security/injection_patterns.py` and `security/read_mode_checks.py`). Which tools this covers is declared
in the tool catalogue (`FILE_TEXT_TOOLS`) and carried by the tool's registry entry; a bridge or tool without the
declaration, an external server and a skill get the full check, and so does a package that registers a bridge under a
built-in name. Under either rule the chat and the voice bridge hand the text to the model inside the frame for tool
output (`autobot_shared/prompt_rules.py::framed_tool_output`), never as a message of its own.

Where the text lies decides too, by the real path after links are followed
(`utils/project_tree.py::in_project_tree`). Below the project root, text that the running system, a person, a chat or
a package put there gets the full check: the data, log, upload, model, transcript and workspace folders of the path
settings, any folder named `data`, logs and backups, installed packages and builds, hidden folders other than
`.github`, settings, prompts, built-in and promoted skills, added plugins, snapshots, and every repository or Python
environment nested in the project other than `AUTOBOT_CODE_SOURCE`. A path that cannot be placed counts as outside.

`read_multiple_files` checks each file on its own: one
that is withheld is listed under `withheld` with its path and the reason, and the others come back. When the check took
characters out of a file's text, the answer says so in `content_note`, because an edit that quotes that text will not
match the stored file.

A command the model proposes is checked as a command before it runs (`AgentTerminalService.execute_command`).

Binary data is not read as text: the `data` of an image or audio part, the `blob` of a resource, and the fields our
screenshot and media tools return (`security/mcp_binary_fields.py`), when the value is strict base64 of a known
image or audio format that agrees with the declared MIME type. SVG and anything else there is checked as text. The
chat and voice paths replace such data with a short note before a model reads the result.
`AUTOBOT_MCP_BINARY_MAX_CHARS` (default `20000000`) caps it.

An external stdio server's reply line is limited to the binary cap plus six times the screen limit (about 21 MB by
default); a longer line stops that server's process. Each running server's pipe can hold up to twice that.

## Who decides on the caller in a worker

A worker calls the tool's handler directly, so no route or router dependency runs. Two checks decide, in order:

1. `MCPDispatcher.dispatch`: the tool's declared permission, and for an admin-only bridge
   (`ADMIN_GATED_BRIDGES`) the turn's role and the role the account holds now, a verified user, and the tools
   closed to chat. The call is recorded. A missing or unknown user is refused while authentication is on.
   The role is read again just before a queued call is sent to the worker.
2. The worker (`_require_caller`): the dispatcher sends `caller` (`role`) beside the call, never in
   its arguments. A call without a role that holds the tool's permission, and is an administrator's on an
   admin-only bridge, is refused. With `MCP_RUN_JWT_ENFORCE=1` the run token must also be the one for that tool.

A handler parameter filled by `Depends` gets a value only for the admin gate (`check_admin_permission`, `True`
for an administrator); any other dependency refuses the call. The filesystem router's workspace binding is
replaced by the `workspace_claim` the dispatcher checked. A router dependency added to a worker-run bridge does
not run there: give the worker its equivalent in the same change.

A tool's arguments are validated into the handler's body model, as over HTTP. A failure names the fields only.

## What a worker reads

A worker's environment carries no Redis credentials or settings. A bridge declares per tool what the backend
reads for it (`declare_call_context`); the dispatcher sends that with the call, and in the worker the same read
functions answer from it. For `vnc_mcp` (`api/vnc_mcp_context.py`): the desktop control lock, the VNC
observations, the VNC server status and the browser service's health. A lock that was not sent reads as held
(input is muted); observations that were not sent are reported as unreadable.

For `browser_mcp` (`api/browser_mcp_context.py`) the backend takes the call's rate-limit slot and sends the
verdict; a call without one is refused.

A new worker is pinged first and answers once its bridge is loaded; only then is the context read. A person who
takes control after that read, while the request is on its way or running, is not seen by that one call. A read
that takes longer than `AUTOBOT_MCP_CALL_CONTEXT_TIMEOUT_S` sends nothing.

`MCP_RUN_JWT_ENFORCE=1` looks a run token up in Redis from the worker, so it needs Redis settings there; without
them every worker call is refused.

The browser tools `page_snapshot` and `intercept_api` need a browser session held in the backend's memory, which a
worker does not have. The browser bridge is closed to chat.

## Caller API

The MCP dispatcher API (`MCPDispatcher.dispatch`) is unchanged.  Isolation
is set at the policy layer; callers and the registry HTTP surface are
untouched.  This satisfies the acceptance criterion "MCP registry and
dispatcher unchanged from the caller perspective."

## Failure Modes

- **Worker crash** -> auto-restart, counted against `restart_max`; after
  the budget is exhausted the bridge is off until the fault window passes.
- **Slow tool call** -> `asyncio.wait_for` timeout kills the worker
  (SIGKILL) and the next call respawns.
- **Parse error on response** -> surfaced as transport error, same recovery
  as crash.

## Validation

- Unit tests: `autobot-backend/services/mcp_isolation_config_test.py` (9 tests)
- Unit tests: `autobot-backend/services/mcp_isolated_runtime_test.py` (8 tests)
- Existing dispatcher tests: `autobot-backend/services/mcp_dispatch_test.py`
  continue to pass (isolation path bypassed because test bridges use the
  `knowledge_mcp` which stays in-process).

## Rollout

The three bridges above are isolated by default. `MCP_ISOLATION_MODE` (default `inprocess`) changes only the
bridges without a category of their own. To change one bridge, or its limits, use the service's `.env`:

    MCP_ISOLATION_MODE=subprocess                 # also isolate the uncategorised bridges
    MCP_ISOLATION_MODE_VNC_MCP=inprocess          # run one bridge in the backend process
    MCP_BRIDGE_MEM_LIMIT_MB_BROWSER_MCP=1024

Validate with:

    journalctl -u autobot-backend -f | grep mcp_isolation
    curl -s localhost:8001/api/mcp/health | jq
