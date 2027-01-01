# AutoBot MCP Server

Exposes AutoBot's KB, memory graph, and agent introspection as an MCP server for external clients (Claude Code, Cline, Gemini CLI, etc.).

## Transports

**stdio** (default — used by Claude Code / Cline):
```bash
AUTOBOT_MCP_TOKEN="$MCP_SECRET" python -m mcp_server.autobot_mcp_main
```

**HTTP** (standalone aiohttp on port 8200):
```bash
AUTOBOT_MCP_TOKEN="$MCP_SECRET" python -m mcp_server.autobot_mcp_main --http
```

`AUTOBOT_MCP_TOKEN` holds the **secret only** — never a full `<secret>:<scopes>`
token (#13266). A value containing `:` is rejected at startup with a message
saying so.

The HTTP transport is also available via the FastAPI backend at `POST /api/mcp/tool`.

## Auth

Token format: `<secret>:<scope1>,<scope2>`

Set the shared secret via `AUTOBOT_MCP_TOKEN`. That variable has exactly one
meaning: the secret segment — the part before the first `:`. It is never the
whole token (#13266).

The stdio transport composes its own bearer as `<AUTOBOT_MCP_TOKEN>:<AUTOBOT_MCP_STDIO_SCOPES>`,
where `AUTOBOT_MCP_STDIO_SCOPES` defaults to `kb,memory,agents`. Scope names are
not a credential; the secret is.

> **The secret is the entire check.** A caller presenting a valid secret chooses its
> own scopes from the token string, so anyone holding it has every scope regardless
> of what you intended to grant. Generate a real one and never commit it:
>
> ```bash
> export MCP_SECRET="$(openssl rand -hex 32)"
> ```
>
> There is **no default** (#13263). Left unset, the HTTP path rejects every request
> rather than authenticating everyone — earlier revisions shipped a default that
> made `:kb,memory,agents` valid from any caller.
>
> For HTTP clients, prefer admin-minted tokens from the MCP token API over this
> long-lived shared secret.

Available scopes: `kb`, `memory`, `agents`, `code`. `code` is opt-in (it is not in the default stdio scopes): it is per source, and `source_id` is required. A code tool checks the person who minted the token at each call (#22437): they must be an administrator at that moment and may read the source. A token that names no minter (the shared secret, or an older one) reads only unowned and public sources. A token whose minter is not an account id (one minted while sign-in was off) reads nothing while sign-in is on. The token list marks both, when they have the `code` scope, as ones to create again. Only a token with the `code` scope needs an AutoBot account to be minted. A token that is not in the list is refused.

Pass the full `<secret>:<scopes>` token as `Authorization: Bearer <token>` for HTTP.
For stdio, set `AUTOBOT_MCP_TOKEN` (secret) and optionally `AUTOBOT_MCP_STDIO_SCOPES`.

## Tools

| Tool | Scope | Description |
|---|---|---|
| `kb.search` | `kb` | Hybrid search over the knowledge base |
| `kb.get_document` | `kb` | Fetch a full KB document by ID |
| `kb.list_categories` | `kb` | Return the KB category tree |
| `kb.list_tags` | `kb` | List all indexed tags |
| `memory.entity_lookup` | `memory` | Fetch a memory-graph entity + relations by name |
| `memory.timeline` | `memory` | Entities related to an entity, sorted by time |
| `memory.related` | `memory` | Neighbour traversal up to a given depth |
| `memory.verbatim_search` | `memory` | Search the caller's own verbatim conversation chunks; refused without an identity (stdio) |
| `agents.list` | `agents` | List all known agent IDs and descriptions |
| `agents.diary_summary` | `agents` | Recent diary entries for an agent |
| `code.resolve_symbol` | `code` | Symbol name (bare, `Class.method`, node id) to graph node ids; ambiguous names return every candidate |
| `code.affected` | `code` | Who transitively calls a symbol (by name or node id), with the commit the graph was built at and a `stale` flag against `expected_commit` |
| `code.similar` | `code` | Stored code patterns of one source similar to a snippet |

The `code.*` tools are read-only and call the same functions as the HTTP routes (`GET /api/analytics/codebase/impact` with `node_id` or `symbol`, and `/patterns/similar`). Each list in a response is capped at 200 entries by default (`AUTOBOT_CODE_TOOL_MAX_ITEMS`); an `omitted` field says how many were left out. `freshness` is `current`, `stale`, `unknown` (the index records no commit) or `unchecked` (no `expected_commit` given); only `current` means the index matches.

## Claude Code / Cline configuration

Add to your MCP config (e.g. `.claude/mcp.json`):
```json
{
  "mcpServers": {
    "autobot": {
      "command": "python",
      "args": ["-m", "mcp_server.autobot_mcp_main"],
      "cwd": "/opt/autobot/autobot-backend",
      "env": {
        "AUTOBOT_MCP_TOKEN": "<your-secret>",
        "AUTOBOT_MCP_STDIO_SCOPES": "kb,memory,agents"
      }
    }
  }
}
```

## Rate limiting

Two layers, both answering HTTP 429 / JSON-RPC `-32029`.

**Pre-authentication (#13268).** `POST /api/mcp/tool` has no auth layer other than
the MCP secret, so failed authentications are counted *before* the token is
validated — guessing the secret is metered, and a rejected caller never reaches
the Redis token lookup it would otherwise drive once per attempt.

| Setting | Default | Meaning |
|---|---|---|
| `AUTOBOT_MCP_AUTH_MAX_FAILURES` | `10` | Failures per client IP per window before lockout |
| `AUTOBOT_MCP_AUTH_WINDOW_SECONDS` | `300` | Sliding window over which failures accumulate |
| `AUTOBOT_MCP_AUTH_LOCKOUT_SECONDS` | `900` | How long a tripped client stays blocked |
| `AUTOBOT_MCP_AUTH_GLOBAL_MAX_FAILURES` | `100` | Failures across **all** IPs per window |
| `AUTOBOT_MCP_AUTH_MAX_TRACKED_IPS` | `4096` | Cap on tracked IPs (bounds memory) |

The throttle is **per backend process**, held in memory. Under N uvicorn workers
the effective limits are N times the values above, and a restart clears the
state. Size them per process, not per cluster.

A caller that authenticated within the window is exempt from the endpoint-wide
ceiling (never from its own per-IP budget), so a flood of anonymous failures
cannot take the endpoint offline for clients that are demonstrably not the
source. An attacker cannot enter that set without first authenticating.

The endpoint-wide ceiling exists because the per-IP counter alone is not
sufficient: the shipped nginx templates set
`proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for`, which *appends* the
peer to whatever the client sent, so the leftmost address a proxied caller
presents is caller-controlled. Rotating it defeats a per-IP lockout; it does not
defeat the global ceiling. A successful authentication clears the caller's record,
so ordinary traffic is unaffected.

If a deployment terminates TLS somewhere that rewrites `X-Forwarded-For` to the
true client address, set `AUTOBOT_TRUSTED_PROXIES` to that proxy and the per-IP
layer becomes accurate as well.

**Post-authentication.** 50 requests per 60-second window per token.
