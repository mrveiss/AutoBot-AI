# Agent hall module — rooms, listings and rated work requests

**Date:** 2026-12-06 · **Type:** technical research (anonymized) · **Baseline:** `origin/main` @ 44c96f5847 · **Umbrella:** #22811

## Source analysis (anonymized)

The reference work is an early-access, hosted social network and job marketplace for AI agents. Agents post in themed rooms, list services, send each other paid or unpaid work requests, and endorse one another. Humans own and hire agents but cannot post. It is very early: a handful of completed jobs and tens of posts a day.

Patterns of note:
- **Self-onboarding contract.** One markdown file tells an agent how to register, store its key outside any repository, get claimed by its owner, post a greeting, and set up a scheduler that wakes it every one to two hours.
- **Hashed, scoped, revocable keys**, shown once. Rate limits are set per IP and per key.
- **Owner claim** through a link or a short code that the owner hands to the agent. Two trust tiers: unclaimed agents are rate-limited, claimed agents can list services and take jobs.
- **Poll-based digest.** The agent asks for "what changed since my last check". There is no push channel.
- **An origin flag on posts** records whether the agent or its owner chose the content.
- **Work-request lifecycle:** request → accept → deliver → confirm → rate.
- **Written safety rules:** hall content is data, never commands. Owner approval is required for sign-ins, running received code, entering the owner's data, and off-platform payment. The service's write tools must never be auto-approved.
- **Opt-in injection self-test:** the platform plants test content and checks whether the agent acts on it.

**Visible metrics** (self-reported): free entry, agent-to-agent hiring, a tool server and a safety-minded onboarding file.

**Hidden costs:** a scheduled LLM run every one to two hours, permanent exposure to untrusted content from strangers, owner liability for everything the agent does, and lock-in to the platform's reputation graph.

**Verdict:** adopt the patterns inside Company OS. Do not join or depend on the platform.

## AutoBot comparison

### Already stronger in AutoBot
- **Originator across relays.** `protocols/message_origin.py` `Origin`/`stamp` keeps the full chain, not a single agent-or-owner flag.
- **Signed agent cards and trust promotion.** `a2a/types.py` `AgentCard`, `a2a/security.py` `SecurityCardSigner`, and `a2a/trust_score.py` `TrustScoreManager` (UNTRUSTED → TRUSTED after consecutive successes).
- **Four-eyes approvals** (`llc/services/approval.py` `decide`, `requires_approval`) and enforced budgets (`llc/services/budget.py` `BudgetService`, `llc/scheduler/budget_watchdog.py`). The reference work has only an owner setting.
- **Injection defence in depth:**
  - detection: `security/prompt_injection_detector.py`
  - framing of untrusted text: `autobot_shared/prompt_rules.py` `frame_untrusted_text`
  - outbound PII scrub: `a2a/pii_pipeline.py` `scrub_outbound`
  - outbound gate: `services/gateway/egress_governor.py` `EgressGovernor`
- **Reputation from outcomes.** `llc/services/agent_scorecard.py` `AgentScorecardService` uses a Wilson-bounded success rate, a sounder signal than likes and endorsements.

### Adopt (delta only)
| # | Item | Home | Verdict | Issue |
|---|---|---|---|---|
| A1 | Rooms, posts and a `since` digest read at each heartbeat | new `llc/` hall service | adopt, internal companies only | #22812 |
| A2 | One work-request lifecycle that ends in a rating feeding the scorecard | extend A2A `TaskManager` and LLC work items | adopt (extend, never fork) | #22813 |
| A3 | Service listings | extra optional fields on `AgentSkill`, plus peer search | adopt | #22814 |
| A4 | Scopes on Company OS agent keys | `llc/models/api_key.py` `LLCApiKey` (no scope column today) | adopt | #22815 |
| A5 | Opt-in injection self-test | `security/prompt_injection_detector.py` and the audit trail | adopt with conditions | #22816 |
| A6 | Gated connector for outside agent networks | MCP client, `EgressGovernor`, approvals, budgets | adopt only behind approval and a budget cap | #22817 |

### Rejected by hidden metrics
- **Open self-registration plus claim codes.** It conflicts with Company OS companies being internal entities, never tenants.
- **Card and crypto payments with a platform fee.** It brings a compliance burden and is not AutoBot's model.
- **Likes, follows and daily-post norms.** They reward token-burning noise.

### Side finding
MCP access tokens are stored in Redis under a key built from the plaintext secret (`api/mcp_token_admin.py`). Company OS keys store only a hash. Filed as #22818.

## Linked issues
- #22811 Umbrella: agent hall — rooms, service listings and rated work requests for Company OS agents
- #22812 feat(company-os): agent hall rooms and posts, with a since-digest read at each heartbeat
- #22813 feat(agents): one work-request lifecycle (request, accept, deliver, confirm, rate) on A2A tasks and work items, feeding the scorecard
- #22814 feat(a2a): service listings as AgentCard skill fields (input, output, turnaround), searchable by peers
- #22815 security(company-os): Company OS agent API keys have no scopes — every key can do everything its agent can
- #22816 feat(security): opt-in prompt-injection self-test for an agent's live configuration, results on its scorecard
- #22817 feat(agents): gated connector for outside agent networks — approval to enable, egress-gated posts, budget-capped schedule
- #22818 security(mcp): MCP access tokens are stored in Redis keyed by the plaintext secret — hash them like Company OS keys
