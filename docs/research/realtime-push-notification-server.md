# Research: self-hosted real-time push-notification server

## Source Analysis: a mature, self-hosted push-notification server (Go, MIT)

### What It Is
A single-binary server that accepts messages over REST and fans them out to subscribers in
real time over WebSocket, with a bundled web UI, separate CLI/mobile clients, and a plugin
system. Mature (multi-year, semver v3, very widely deployed, actively maintained as of 2026-10).

### Architecture & Key Patterns
- **Modular monolith:** `api/` (handlers) · `auth/` · `database/` (ORM over SQLite/MySQL/Postgres) · `model/` · `router/` · `plugin/` · `config/` · `runner/` · `ui/` (SPA).
- **Three principal kinds:** *applications* (send-only tokens), *clients* (receive/manage tokens), *users* (basic auth). Each route declares which principal it accepts (`RequireApplicationToken`, `RequireClient`, `RequireElevatedClient`, `RequireAdmin`, `RequireApplicationOrClient`).
- **Composable auth evaluator:** a route passes an ordered list of handler funcs, each returning a tri-state (`ok` / `not-elevated` / `forbidden`); the evaluator maps state to 401/403 with a specific reason (`auth/authentication.go:103-150`).
- **WebSocket hub:** per-user client registry, ping/pong liveness (`pongTimeout = pingPeriod + pongTimeout`), origin allow-list as regexes, server-initiated disconnect when a user/client is deleted (`api/stream/stream.go`).
- **MCP endpoint:** a stateless streamable-HTTP MCP server, constructed per request and bound to the calling application's identity, exposing one tool `send_message` (`api/mcp.go`).
- **Plugins:** compiled shared-object plugins with capability interfaces (messenger, storage, webhook, displayer), per-user enable/config, compat shim for API versions (`plugin/manager.go`, `plugin/compat/`).

### Notable Implementation Details
- **Session elevation (sudo mode):** a client session carries `ElevatedUntil`; destructive/admin routes require an unexpired elevation, renewable via `/client:elevate` with a bounded duration; login grants a 1 h default (`model/elevate.go`, `auth/authentication.go:320`).
- **Signed, key-pair tokens:** new tokens are an Ed25519 seed; the server stores only the *public* form. A client may present a signed timestamp (`ident.pubkey.iat.sig`) — replay-bounded to ±15 min — so the secret never crosses the wire (`auth/token.go`). Typed prefix makes tokens greppable by secret scanners.
- **Two-generation decay map:** a generic map that expires entries in bulk by swapping two generation buckets instead of per-key TTL timers — O(1) cleanup, zero background goroutines; used for short-lived OIDC state (`decaymap/decaymap.go`, 68 lines).
- **Fractional indexing:** lexicographic base-62 order keys (`KeyBetween(a,b)`) so reordering a list item writes one row, not N (`fracdex/`, used for application sort order).
- **Agent-facing tool schema doubles as docs:** priority semantics (0 silent, 1-3 low, 4-7 normal, 8-10 high) written into the JSON schema description; `DestructiveHint=false` annotation.

### Strengths
- Very small surface, one binary, embedded DB default — trivial ops.
- Principal model is explicit per route; reasons for 403 are specific.
- Tokens never stored in recoverable form in the new scheme; sign-a-timestamp limits bearer replay to the accepted timestamp window; it does not prevent reuse inside that window (no nonce store, see Weaknesses).
- Generous test coverage (every package has `_test.go`, race/no-race variants for the plugin manager).

### Weaknesses / Limitations
- No delivery guarantees beyond "stored + pushed if connected"; no per-subscriber ack/cursor, no retry/fan-out queue.
- Native shared-object plugins: must be built with the exact toolchain/dep versions; no sandboxing — a plugin runs in-process with full privileges.
- Horizontal scaling absent: the WebSocket hub is in-process memory; multiple replicas do not share subscribers.
- The ±15 min timestamp window is a replay window, not replay protection (no nonce store).
- MCP endpoint deliberately disables localhost protection (relies on token auth + reverse proxy).

### Visible vs Hidden Metrics
- **Visible:** large star count and container pulls (self-reported badges, but third-party-hosted counters); mobile + CLI ecosystem; MCP support; simple REST API.
- **Hidden:** plugin ABI fragility (rebuild every release); single-node hub ceiling; token-format migration (legacy random tokens coexist with enhanced ones, two code paths in auth); an adopter of the MCP tool inherits a send-anything-as-this-app capability for any agent holding the token.
- **Weighing:** for a single household/team server the hidden costs are negligible and the design is close to ideal. For a multi-node platform, the in-process hub and in-process plugins are the parts *not* to copy; the small primitives (elevation, signed tokens, decay map, fractional index, per-route principal declaration) are portable and carry little hidden cost.


## AutoBot Comparison: reference work → AutoBot (focus: sending messages to apps and other systems)

Audit base: `origin/main` @ 2026-10-20. Files read: `autobot-backend/services/notification_service.py`,
`api/push.py`, `services/gateway/adapters/*`, `services/gateway/egress_governor.py` (referenced).

### What We Already Do Better
- **More delivery channels:** `NotificationChannel` = email, Slack, webhook, in-app, Telegram (`notification_service.py:80-87`); plus Web Push with VAPID + SSRF check (`api/push.py:66`) and a gateway with Discord/Matrix/Signal/Teams/WhatsApp/iMessage adapters. The reference work has one channel (its own WebSocket).
- **Egress governance:** outbound webhooks pass `egress_governor.evaluate` before sending (`notification_service.py` webhook path, #14540). The reference has no outbound policy.
- **Per-channel failure isolation:** one broken channel does not stop the others (`send()`, lines 301-348).

### What We Can Adopt
| # | Candidate | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|
| A1 | **Send-only application tokens + inbound "post a notification" endpoint** — external systems (CI, cron, home-lab scripts) push a message into AutoBot, which fans it out over the configured channels | `NotificationService` is called only internally (workflow events); no route takes an external caller's message; no send-only token principal found in `api/*.py` | AutoBot becomes the notification hub for other systems | a new principal type to keep in the threat model; per-token rate limit needed | adopt-with-conditions (token stored hashed via the secrets manager; route goes through approval/egress rules) | moderate |
| A2 | **MCP `send_notification` tool bound to the caller's token** | AutoBot has MCP servers (`api/knowledge_mcp.py`, `git_mcp.py`, `filesystem_mcp.py`); none exposes notification sending (grep `send_message\|notify` in `api/*mcp*.py`: 0 hits) | agents (AutoBot's own and external) can notify a person with a schema that documents priority semantics | an agent with a token can spam; needs rate limit + #14537 approval-gating answer | adopt-with-conditions | moderate |
| A3 | **Priority levels (0 silent … 8-10 urgent) routing to channels** | `grep -i priority` in `notification_service.py` and `push_notification_service.py`: 0 hits; routing is by event type only (`NotificationConfig.channels`) | "urgent → push + Telegram, low → in-app only" without per-workflow config sprawl | one more field on every config; migration of stored configs | adopt | trivial–moderate |
| A4 | **Rich message extras:** markdown flag, click URL, image URL carried through to channels that support them | payload is a rendered `string.Template` text only (`render_template`, line 349) | actionable notifications (open the approval page directly) | per-channel capability mapping; click URLs must stay internal-safe (disclosure rule) | adopt | moderate |
| A5 | **Web Push and gateway adapters as `NotificationChannel`s** | `NotificationChannel` lacks web-push, Discord, Matrix, Signal, Teams, WhatsApp, though the senders exist; gateway is TEMP DISABLED (#14904) | every adapter already written becomes reachable from workflow events | blocked on #14904's decision for the gateway half | web-push: adopt; gateway: blocked_by #14904 | moderate |
| A6 | **Signed outbound webhooks** (HMAC over body + timestamp header) — the reference's signed-timestamp idea applied outbound | webhook headers are only Content-Type + User-Agent (`notification_service.py` ~line 548) | receivers can verify the message came from AutoBot and reject requests outside the timestamp window; rejecting a replay inside the window also needs the receiver to track used request IDs | per-target secret, held in the secrets manager | adopt | trivial |
| A7 | **Durable delivery record + retry** | failures are logged and dropped (`send()` except-branch); no retry/attempt in the file; mobile push has the same gap (#15325); gateway queue drops on full (#17291) | no silently lost "approval needed" alerts | queue/backoff state to own — use the existing Celery app, not a new queue | adopt (one fix for the class, linking #15325 and #17291) | moderate |

### Rejected by hidden metrics
- **In-process WebSocket hub as the subscriber model** — AutoBot already has WebSocket fan-out plus Redis; copying a single-node hub adds a second signalling mechanism (#17294 counts ten-plus already).
- **Native shared-object plugins** — no sandbox; conflicts with the plugin-loading threat model.
- **Two-bucket decay map / fractional indexing** — useful, but not about message sending; left out of this scope.

### Gaps & Opportunities (by impact)
1. A7 delivery durability — lost alerts are a defect a user sees.
2. A1 + A2 inbound send API and MCP tool — the actual "send to/from other systems" capability.
3. A3 + A4 priority and rich extras.
4. A5 channel unification; A6 webhook signing.

### Specific Code/Files Affected
- `autobot-backend/services/notification_service.py` — `NotificationChannel` (+web_push, gateway channels), `NotificationConfig` (+priority routing, webhook secret ref), `_send_webhook` (signature header), `send()` (durable attempt record, Celery retry).
- `autobot-backend/api/` — new notification ingest route + token principal; new MCP server module for `send_notification`.
- `autobot-backend/services/push_notification_service.py` — called from `_dispatch` as a channel.
- `autobot-backend/celery_app.py` — retry task.

## Linked issues

- #19025 umbrella(notifications): a dependable send hub — no lost alerts, signed webhooks, priority routing, inbound + MCP sending
- #19026 reliability(notifications): durable delivery record + retry (A7; one fix for the class, also #15325, #17291)
- #19027 security(notifications): outbound webhooks are unsigned — add timestamped HMAC signatures (A6)
- #19028 feat(notifications): priority levels that route to channels (A3)
- #19029 feat(notifications): send-only tokens and an inbound endpoint so external systems can notify through AutoBot (A1)
- #19030 feat(mcp): a send_notification tool bound to a send-only token (A2)
- Not filed: A4 (rich message extras) and A5 (Web Push and gateway adapters as notification channels). #19025 lists them as out of scope, to be filed if wanted; the gateway half depends on #14904.
