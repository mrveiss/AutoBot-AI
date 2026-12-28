# Agent integration-gateway patterns

**Date:** 2026-11-26 (AutoBot facts re-checked 2026-12-19) · **Type:** technical research (anonymized) · **Baseline:** `origin/main` @ a7554bcbfb, re-checked at 62b3c4ed68 · **Umbrella:** #22296

## Linked issues

- #22296 Research: agent integration-gateway patterns — adoption tree
- #22291 feat(audit): one durable audit seam for every tool call — redacted arguments and outcome, on every route
- #22292 feat(privacy): reversible PII placeholders on tool results — the model sees tokens, writes get real values
- #22293 feat(approvals): argument-threshold rules in AI lines — escalate a tool call by its declared arguments
- #22294 feat(approvals): required_approvals on a tool-call approval — N distinct approvers for high-risk calls
- #22295 feat(mcp): always namespace remote MCP tools by server, with an alias period

## Source analysis (anonymized)

### What it is

The reference work is a hosted, proprietary integration gateway for AI agents, sold to small EU companies. It is in early access, with no public code and indicative pricing. A single remote MCP endpoint connects hosted assistants and custom agents to business systems: accounting, company registers, mail, team chat, CRM and payments. Only the vendor's public product pages and terms were read. Nothing was run.

### Architecture and key patterns

- **One remote MCP gateway.** Tools are namespaced by system (`<system>.<action>`), and every tool is tagged read or write.
- **Out-of-band credential capture.** The user signs in to each connected app on a connect page, never in the chat. Each connection has its own encryption key, held in a cloud key-management service in an EU region.
- **Tokenization proxy.** Tool results pass through the gateway, which replaces identifiers with typed placeholders (`NAME_1`, `ID_7`, `IBAN_2`, `EMAIL_3`) before the model sees them. The real values are restored just before a write call runs. Amounts, dates and product names stay readable.
- **Model gateway.** Assistant clients can point at an EU-hosted model endpoint. The upstream providers are not named.
- **Policy layer.** Reads run at once; writes and sends need user approval. Rules such as "an invoice above a set amount needs a second approval" are configurable.
- **Audit log** of every tool call, with a developer dashboard and a disconnect API.

### Notable implementation details

- Placeholder round-tripping (tokenize on read, restore on write) lets an agent act on personal data it never sees in clear text.
- The approval gate is keyed on the tool's read or write class, plus value thresholds per rule.
- Each token is decrypted for one request only.

### Strengths

- A clear, low-friction model: one URL, approvals by default, and credentials kept out of the chat.
- Regional connectors and EU data residency as the selling point.

### Weaknesses and limitations

- Beta. There is no SLA below the custom tier, the service is provided "as is", and liability is capped low.
- How the tokenization proxy detects identifiers is not described, and nothing says how missed identifiers are handled. Tokenized data is still personal data under GDPR, as the vendor's own page says.
- The terms state that the service does not verify whether a requested action is correct.
- More connectors are claimed than are shown.
- It is a hosted trust intermediary: every credential and every tool result passes through a third party.

### Visible vs hidden metrics

- **Visible (all self-reported):** a connector count, "zero secrets shown to the AI", EU hosting, no training on customer data, a free tier, and per-user pricing for the tokenization proxy and the model gateway.
- **Hidden:**
  - A new trust root that holds every credential and every data flow.
  - Lock-in to a proprietary MCP surface.
  - A beta service with no SLA.
  - Unmeasured tokenization accuracy.
  - Per-call pricing that grows with background agents.
- **Weighing:** the offer suits a small company that uses hosted assistants. For a self-hosted platform the hidden cost, a third-party intermediary, defeats the main purpose. What is worth taking is the *patterns*: read/write approval classes, the reversible placeholder proxy and out-of-band credential capture. The service itself is not worth taking.

## AutoBot comparison

Compared against `origin/main` at a7554bcbfb on 2026-11-26. Every audit below was re-checked at 62b3c4ed68 on 2026-12-19 and still holds. Code is cited by symbol rather than line number, so the references survive edits.

### What we can adopt

| # | Pattern | Audit (what exists) | Delta | Visible benefit | Hidden cost | Verdict | Effort | Issue |
|---|---|---|---|---|---|---|---|---|
| A1 | Reversible PII placeholders on tool results (typed tokens, restored at write) | ABSENT. In `autobot-backend/a2a/pii_pipeline.py`, REDACT and HASH are one-way and keep no map. The scrubber runs on chat input, A2A and tracing, not on tool results going to the LLM. There is no name or IBAN detector. `git grep` for `pseudonym`, `detokeni`, `rehydrat` and `pii_map` finds nothing relevant. | A per-turn, session-scoped placeholder map. Tool results are scrubbed before the LLM sees them, and values are restored at the tool-dispatch seam for mutating tools. Add name and IBAN detectors. | The model never sees PII in clear text, including on external LLM providers. | A missed identifier leaks silently. Placeholders can confuse the model's reasoning, for example about names. The map is itself sensitive state: it needs a TTL and must never be logged. It interacts with `docs/developer/REDACTION_BOUNDARY.md`. | adopt-with-conditions: opt-in per provider or company, and a measured detector false-negative rate before it becomes the default | significant | #22292 |
| A2 | Value-threshold rules on tool arguments (amount above X needs extra approval) | PARTIAL. The only amount gate is the Company OS budgets (`autobot-backend/llc/api/budget.py`). `enforce_line` (`services/ai_line_enforcement.py`) receives `params`, but uses them only to bind an approval to the call that was shown (`shown_call_fingerprint`) and for learned auto-approve rules. No rule tests an argument's value. | An argument-predicate rule type in the AI-lines policy, evaluated in `enforce_line`. | Fine-grained control without forcing approval on every write. | Argument schemas are brittle across MCP and plugin tools, and the rule language grows. | adopt-with-conditions: start with a typed, declared-argument predicate on catalogue tools only | moderate | #22293 |
| A3 | Second approver (N-of-M) for high-risk tool calls | PARTIAL. `autobot_shared/approval_four_eyes.py` only forbids self-approval. The decision path (`services/agent_terminal/decision_session.py`) is single-approver. `git grep` for `required_approvals` and `min_approvals` finds nothing. | `required_approvals` on an approval, with the four-eyes check applied per approver. | Real dual control for money-moving or destructive actions. | Approval latency. One-admin companies need the existing self-approve-flagged fallback. | adopt-with-conditions: reuse the four-eyes rule from #18430, do not fork it | moderate | #22294 |
| A4 | Durable audit of every tool call, with redacted arguments and an outcome digest | PARTIAL. External MCP calls are audited durably and fail closed, but the row's `details` carry no arguments (`services/mcp_external_bridge.py` `_tool_call_fields`, called with only `server_uri`). AI-line outcomes are best-effort. Built-in chat tools and AutoBot's own MCP server (`mcp_server/autobot_server.py`, no audit call) are not audited. `chat_workflow/step_evidence.py` records the data, but only in chat history. | One audit seam at tool dispatch for every route, writing redacted arguments and an output digest to the `audit_logs` hash chain. | One answer to "what did the agent do", on every route. | Audit volume, and PII in arguments, so redaction is mandatory. Write latency on the hot path. | adopt | moderate | #22291 |
| A5 | Remote MCP tools namespaced by default (`system.action`) | PARTIAL. `services/mcp_aggregation.py` prefixes `{server_id}__` only when a name collides. | Always namespace remote tools. | Unambiguous tool provenance for approvals and audit. | Renaming tools that prompts and workflows already reference needs an alias period. | adopt-with-conditions | trivial to moderate | #22295 |

### What we already do better

- **Effect classes that fail closed.** `ToolEffect` in `autobot_shared/tool_catalogue.py` has READ, WRITE, STATE, EXEC and DELEGATE, and `ai_lines.is_mutating` treats an unknown MCP or plugin tool as mutating. That is richer than a binary read/write tag.
- **Credential custody.** `autobot_shared/secrets_envelope.py` wraps a random data key per secret with a vault key derived by HKDF from system, user, company and role. Capture is out of band, through the OAuth flow and the secrets page, and MCP credentials are decrypted only at connection time. Everything is self-hosted, so there is no third-party trust root.
- **A tamper-evident audit chain** (`autobot_shared/audit_chain.py`). The reference work advertises only "an audit log".

### Gaps and opportunities, by impact

1. A4, the audit gap on every route (#22291). It is cheap, and the other items depend on it.
2. A1, reversible PII tokenization (#22292). It is the largest new capability and fits AutoBot's privacy positioning.
3. Secrets never in the model's context is not enforced: `services/agent_secrets_integration.py` `get_secrets_for_agent` returns decrypted values to agents. This is already tracked in #17220 and #22289, so the work goes there and needs no new issue.
4. A2 and A3, policy refinements (#22293, #22294).
5. A5, hygiene (#22295).

### Specific code and files affected

- **A1:** `autobot-backend/a2a/pii_pipeline.py` (a reversible mode and detectors), `chat_workflow/tool_dispatch_guards.py` (scrub results, restore arguments), `docs/developer/REDACTION_BOUNDARY.md`.
- **A2:** `autobot_shared/ai_lines.py`, `services/ai_line_enforcement.py`, `autobot_shared/tool_catalogue.py` (a declared argument schema).
- **A3:** `autobot_shared/approval_four_eyes.py`, `services/agent_terminal/decision_session.py`.
- **A4:** `chat_workflow/tool_dispatch_guards.py` (the single seam), `mcp_server/autobot_server.py`, `services/mcp_external_bridge.py` (redacted arguments).
- **A5:** `services/mcp_aggregation.py`.

### Related existing issues

- Secrets: #17220, #22289, #16406
- MCP: #13228, #17806
- Audit: #22130, #17736, #21137, #18821
- Governance: #13587, #13589, #18300, #22282
- PII: #17406
