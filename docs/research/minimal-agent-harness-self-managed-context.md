# Minimal agent harness with self-managed context

Research note on a reference work: a vendor research group's coding-agent harness that minimises the model-facing
surface (one shell tool, a short descriptive prompt, a model-editable transcript, a per-turn meter).

## Source Analysis: the reference work

### What It Is
A coding/terminal agent harness built on the thesis that general methods outgrow built-in knowledge: preset workflows, big tool suites, fixed timeouts and threshold compaction help weak models but cap frontier ones. The reference work gives the model a ~200-word descriptive (rule-free) runtime prompt, exactly one `bash` tool with a model-chosen timeout, an editable transcript file it manages itself, and a per-turn meter (context size, tokens incl. cached share, cost, elapsed time). Around that minimal model-facing core is a large human-facing product: TUI, web UI, desktop app, an editor-protocol server, MCP client, multi-provider auth (several hosted model providers and any OpenAI-compatible endpoint), sessions/resume, per-turn undo snapshots, HTML export, a benchmark-framework adapter. Alpha; no sandbox and no approval prompts by design.

### Architecture & Key Patterns
- **Monolithic Python package** its single package: `runtime/agent.py` (~114 KB, the loop), `runtime/providers.py` (~103 KB, wire adapters), `runtime/compaction.py`, `runtime/calltrace.py`; UI layers `tui.py`, `ui.py` (~180 KB), `server.py`, `web/app.js` (~320 KB), `workbench.*`; integrations `acp.py`, `mcp.py`, `copilot_bridge.py`, `integrations/harbor.py`.
- **Runtime is stdlib-only** (Python 3.9+, default Responses API path) so it can be dropped into any benchmark container.
- **Transcript-as-file:** state lives in `<session>/transcript.json`; the loop writes it after every turn and SHA-hashes it. Before each model call (`load_transcript_if_edited`) it detects an edit by hash, adopts the edited items, re-appends the current turn's tail, logs an edit journal entry with before/after token estimates, and tells the model via a `[harness]` note.
- **Meter line** appended after each turn (`status_line`): `turn N | context X / window | total in (cached) out | $cost | min elapsed`.
- **Single tool:** `bash -lc` in its own process group; `timeout_s` 1–86400 chosen by the model; detach with `nohup … &` taught in the tool description; output written to a per-call file, middle-truncated to `tool_output_max_chars` (40k) with a pointer to the full file; 4 MB read cap.
- **Hooks:** `pre_bash_hook` (can block) and `post_bash_hook`; env filtered by a `shell_environment_policy`.
- **Budget stop:** `max_cost_usd` hard stop; refuses to run if past cost is unknown.
- **Compaction off by default**; a last-resort fallback summarises only on window overflow (implementation adapted from an existing open-source harness).

### Notable Implementation Details
- **Edit rollback safety:** an edited transcript becomes `transcript.last_good.json` only after the API accepts it; `ModelError.rejects_transcript_edit()` classifies 400s / 422 content-schema errors / in-stream "no tool call found for function call output" as "your edit broke the history", so the harness reverts instead of dying. `repair_tool_pairs()` fixes orphaned tool call/result pairs.
- **Prompt-cache keepalive during long commands** (`_wait_command` / `_refresh_cache`): while a bash command runs longer than `cache_keepalive_s` (<300 s), and only when cached-read price < cache-write price, it re-sends the last wire request in a background thread to keep the provider cache warm; disables itself on 400/404/422. Cost of keepalive is accounted.
- **Multi-process session sync:** terminal and browser can open the same session; `sync()` uses the hash stored in `meta.json` to distinguish "another process of the same harness saved" from "a person/model edited the file".
- **Interactive vs headless tool schema:** interactive mode adds a required human-readable `description` arg to bash; headless/benchmark mode omits it to save tokens.
- **Images by file reference:** the model "views" an image by adding an image part to its own transcript; `viewed_images()` tells viewing apart from editing.
- **Mid-turn steering queue** (`queue_message`, `take_pending`), cancel via process-group SIGKILL.
- Prompt is small enough to quote in full in the report (descriptive: "nothing else is decided for you… edit transcript to manage context… reply without a tool call to end").

### Strengths
- Clear, testable thesis with published head-to-head numbers on five benchmarks × three frontier model families.
- Very low model-facing overhead (~0.35K tokens before the task).
- Model-chosen timeouts + detach pattern removes a whole class of fixed-timeout failures.
- Self-managed context with crash-safe rollback (last-good copy, edit-rejection classifier, tool-pair repair).
- Cost/time awareness surfaced to the model every turn; hard cost cap.
- Cache-keepalive economics is a genuinely novel cost optimisation.
- Honest about the regime boundary: README states weaker models do worse than with first-party harnesses.

### Weaknesses / Limitations
- **No sandbox, no approval prompts** — commands run with user permissions; README pushes isolation to the user (container/VM). Prompt injection from repo/web content is acknowledged and unmitigated inside the boundary.
- **Weaker-model regression** (own numbers on its terminal benchmark: three lower-tier models score 23.8–34.9% against 28.9–41.6% with their first-party harnesses).
- Very large single files (agent.py 114 KB, providers.py 103 KB, ui.py 180 KB, app.js 320 KB) — maintainability debt.
- Alpha, ~1 month old; macOS/Linux only.
- Bash-only means no structured tool results, no typed permissions per action, no auditable intent beyond the command string.
- Self-editing transcript lets a steered model erase evidence of what it did from its own context (journal still records edits).

### Visible vs Hidden Metrics
- **Visible:** highest score + lowest cost in all 11 settings, 5.1 pts higher at 45% lower cost vs first-party harnesses, 17–62% faster rerun — **all self-reported** by the authors (paper + README), not independently verified; benchmark/model names include versions we cannot check.
- **Hidden:** (1) safety — removing tools/approvals removes the policy chokepoints where an operator enforces what an agent may do; (2) model dependence — the gain inverts below frontier tier, so the harness quality is coupled to which model you can afford/host; (3) context self-editing is a new failure mode (history corruption) needing the rollback machinery; (4) single-tool bash loses structured observability per action; (5) code-size concentration.
- **Weighing:** for a single developer on a trusted machine with a frontier API model, visible wins likely hold. For a multi-user platform that runs local/smaller models, enforces egress/approval policy and needs per-action audit, the hidden costs dominate: the core thesis cannot be adopted wholesale, but individual mechanisms (meter, model-set timeouts + detach, cache keepalive, edit rollback, rule-light prompt mode) are separable and cheap.


## AutoBot Comparison: the reference work → AutoBot

Audited against `origin/main` @ df885ca14b, 19.12.2026.

### What We Can Adopt

| # | Candidate | AutoBot target | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|
| A1 | **Per-turn meter shown to the model** (context used / window, tokens, cost, elapsed) | `autobot-backend/agent_loop/loop.py` think-prompt assembly | `grep -nE 'cost\|context_window\|budget' agent_loop/loop.py` → only retry/novelty budgets (lines 222–1942); no usage figure reaches the prompt. Spend is tracked (`services/llm_cost_tracker.py`) and gated (`services/chat_budget_gate.py`) but never shown to the agent | model can self-pace, stop exploring when expensive | a volatile line breaks the cached prefix if placed early (#17278 is exactly that bug class); tokens per turn | **adopt-with-conditions**: append at the tail only, behind a flag, measured | trivial |
| A2 | **Model-set per-command timeout + detached jobs** | `tools/terminal_tool_schema.py` `execute_command`, `services/agent_terminal/service.py:623` | `execute_command` params are `conversation_id, command, description` — no timeout; the loop applies the fixed `TOOL_CALL_TIMEOUT_MS` (30 s, `autobot_shared/tool_timeouts.py`) via `agent_loop/timeouts.py`; no background/detach handling (`grep -il 'nohup\|detach\|background'` on terminal code: 0 files) | builds, test suites, downloads stop dying at 30 s | must be clamped by the env-backed ceiling and `TOTAL_TASK_TIMEOUT_MS`; detached processes outlive the approval context — need ownership, kill-on-session-close, and the approval gate must judge the detached command too | **adopt-with-conditions**: optional `timeout_s` clamped to SSOT max; detach only via a managed job API, never raw `nohup` | moderate |
| A3 | **Prompt-cache keepalive during a long tool call** (re-send last request when cache read < write price) | `llm_shared/providers/anthropic.py` (sets `cache_control` at 341/353), pricing in `llm_shared/pricing/` | `grep -rniE 'keepalive\|cache.*warm'` in `llm_shared`, `agent_loop` → only HTTP pool keepalive and `openai.py:70` byte-stable payloads; no cache refresh | saves re-write cost when a tool call exceeds the cache TTL | spends tokens to save tokens — only positive for cloud providers with priced cache writes; zero value for local Ollama/vLLM (the common AutoBot path); extra egress call | **adopt-with-conditions**: cloud-provider-only, pricing-gated, after the cache-layering contract (#16836) lands | moderate |
| A4 | **History-integrity guard: last-good snapshot + classify provider 400s as "history broken" + repair orphaned tool call/result pairs** | `chat_history/context_overflow.py` (summarisation), `llm_shared/providers/*` error mapping | `grep -rnE 'repair.*tool\|orphan.*tool\|unpaired'` in `llm_shared`, `chat_workflow`, `agent_loop` → no tool-pair repair; `context_overflow._pick_boundary` snaps cuts to turn starts (prevention only, no recovery path) | a compaction or truncation that splits a tool pair recovers instead of failing the run | small; must not hide real 400s (narrow classifier like the reference's 422 regex) | **adopt** | moderate |
| A5 | **Compaction as a last resort, not at a fixed threshold** | `chat_history/context_overflow.py` (`_DEFAULT_COMPRESS_THRESHOLD = 0.90`) | auto-summarise at 90 % is a fixed preset | fewer lossy summaries for capable models | AutoBot's main path is local/smaller models, where the reference's own data says presets win | **rejected-by-hidden-metrics** (keep; at most a per-model-tier option later) | — |
| A6 | **Model edits its own transcript file** | — | no equivalent | context self-management for frontier models | lets an injected/steered agent erase its own trail from context; needs the whole A4 machinery; conflicts with approval audit and session-ownership model (`docs/developer/THREAT_MODEL.md`) | **rejected-by-hidden-metrics** | significant |
| A7 | **One-tool, rule-free prompt mode** | — | AutoBot has many typed tools with per-tool approval/risk classes | fewer prompt tokens; reported higher scores on frontier models | removes the policy chokepoints (approval gate, egress policy, per-tool audit) AutoBot is built around; result inverts on smaller models | **rejected-by-hidden-metrics** | — |

### What We Already Do Better
- **Safety boundary:** command risk assessment + approval workflow + audit logging on every terminal command (`tools/terminal_tool_schema.py` `SECURITY_FEATURES`), guard profiles (`agent_loop/guard_profile.py`), pre-action verification (`agent_loop/pre_action_verifier.py`). The reference has no sandbox and no approvals.
- **Budget enforcement before the call:** `services/chat_budget_gate.py` refuses a request by user/tenant policy before the LLM call; the reference has only a single-session `max_cost_usd`.
- **Oversized output:** `agent_loop/tool_output_spill.py` (#13692) spills to a run-scoped artifact with a re-readable anchor, flag-gated until measured — equivalent to the reference's per-call output file + middle truncation, and more disciplined (off until a benchmark shows the win).
- **Compaction keeps user intent verbatim:** `context_overflow._preserved_user_messages` (cap 40) and turn-boundary snapping (#14066) — the reference's fallback summarises without that guarantee.
- **Local-model reliability:** the reference concedes weaker models do worse with it; AutoBot already has a dedicated umbrella for that regime (#20842).
- **Structure:** AutoBot's 600-line file cap vs. the reference's 100–320 KB single files.

### Gaps & Opportunities (by impact)
1. **A2 model-set timeout + managed background jobs** — highest user-visible impact (any command >30 s fails today). New gap; no existing issue found (`gh issue list --search "long-running command"`, `"timeout_ms tool"`).
2. **A4 history-integrity recovery** — prevents run failures from split tool pairs. New gap.
3. **A1 agent-visible meter** — partial home in #19755 (agent runs have no context accounting) and #21636 (budget before each call); the delta is *surfacing* the figures to the model.
4. **A3 cache keepalive** — depends on #16836 / #16767 (prompt-cache layering contract).

### Specific Code/Files Affected
- `autobot-backend/tools/terminal_tool_schema.py`, `autobot-backend/tools/terminal_tool.py:270`, `autobot-backend/services/agent_terminal/service.py:623` — optional `timeout_s`, managed job start/poll/kill (A2).
- `autobot_shared/tool_timeouts.py` — env-backed max for a model-requested timeout (A2).
- `autobot-backend/agent_loop/timeouts.py` — `bounded_tool` honours the clamped per-call value (A2).
- `autobot-backend/chat_history/context_overflow.py`, `autobot-backend/llm_shared/providers/` — last-good snapshot, narrow "history rejected" classifier, tool-pair repair (A4).
- `autobot-backend/agent_loop/loop.py` — tail-placed meter line behind a flag (A1).
- `autobot-backend/llm_shared/providers/anthropic.py`, `autobot-backend/llm_shared/pricing/` — pricing-gated cache refresh during long tool calls (A3).

## Linked issues

- #23432 feat(agent-terminal): every command dies at the fixed 30 s tool budget — let the agent request a clamped timeout and run managed background jobs
- #23433 feat(llm): a history with an unpaired tool call/result fails the run — repair pairs, classify history-schema errors, fall back to the last accepted history
- #19755 feat(company-os): agent runs have no context accounting or compaction (addition: agent-visible run meter)
- #21636 feat(company-os): check the agent's budget before each LLM call in a run (addition: expose remaining budget to the meter)
- #16836 feat(llm): a written prompt-cache layering contract (addition: cache refresh during long tool calls)
