# Voice/text desktop agent with a local action guard

Research doc for a reference work: an open-source, cross-platform desktop agent that controls a real desktop by voice or text through pluggable cloud or fully local models, built around a local approval and target-verification guard.

## Linked issues

- #23346 Research: local action guard for desktop and browser actuation — adoption tree
- #23347 security(mcp): an MCP bridge approval gate accepts a model-supplied approved: true — the model can approve its own redis_delete
- #23348 security(browser): index-addressed actions are approved and run by number — bind the approval to the element's role and name
- #23349 security(desktop): desktop clicks and keystrokes are sent without re-reading the screen — re-check the target area just before input
- #23350 security(browser): a relaxed browser-actions category is blind to consequence — add-only escalation for pay/delete/send/agree targets
- #23351 bug(voice): the audio context collector imports get_voice_processing_system, which does not exist, and swallows the failure
- #23352 decision(voice): local fast path for exact voice commands vs every turn through the agent

## Source Analysis: a cross-platform voice/text desktop-control agent

### What It Is
A single-user desktop application (Electron) that opens apps, points, clicks, scrolls, types, labels the screen and records short clips on macOS, Windows and Linux (X11, Hyprland, GNOME Wayland via portal; other Wayland compositors experimental). Models are pluggable: subscription-backed and API-key cloud providers, OpenAI-compatible gateways, streaming "live" voice+screen sessions, and a fully local mode (bundled Whisper speech-to-text and a small vision-language model). Early but shipping: signed installers, auto-updates, CI, many UI languages.

### Architecture & Key Patterns
- One main process owns the action loop; renderer windows (command bar, overlay, setup, approval review) use narrow, direction-specific IPC with sandboxing and context isolation.
- One adapter per model provider; one driver per OS, plus accessibility-tree readers (macOS AX, Windows UI Automation, Linux AT-SPI) producing a per-request **control map**.
- An **action guard** sits between every model-proposed step and OS input: review policy, a local consequence classifier, a review window and an input guard.
- A headless/CLI port of the action loop with a terminal approver.
- A **local command fast path**: exact-match commands and saved workflows run with zero model calls.
- Step coordinates normalized to 0–1000 of the screen; a batch is validated whole before its first input.

### Notable Implementation Details
- **The model cannot grant itself permission.** Every click, non-navigation key, text entry, recording and region copy is reviewable; a model "confirmed" flag is ignored. A model may *declare* an effect (pay, delete, run, send, move, agree) — that can only add a question, never remove one.
- **Local consequence classifier:** control names matched against per-effect word lists in ~15 languages, plus foreground-app context (Return in a terminal = run, in a chat app = send) and key context. Unknown or unreadable target → ask. The most expensive reading wins.
- **Ask levels:** "only when it matters" (default), "every action", "never"; switching provider resets "never" to the default; model output and tool results cannot change the level.
- **Approval UX rules:** show action, app and exact text with hidden characters made visible; never show the model's own description of its plan; long text must be scrolled to the end before Allow; input in the first 400 ms ignored; no answer within 24 s means no (a timer is never consent). Spoken "Allow" accepted only via local STT, only after the question appears, and never for paying, deleting, running a command or an unreadable target.
- **Time-of-check/time-of-use defences:** re-check foreground window and focused control (hashed id and position only, never its text) before and just before typing; compare the focused control's screen patch — or the whole window/screen as fallback — with the picture the decision was based on; tolerate a few pixels; count (not record) the user's own clicks/keys since that picture and widen the check if any; pause rather than send during window transitions.
- **No automatic retries** of clicks or typing; "no visible change" returns an instruction to inspect the next frame and not repeat; repeated identical steps are detected.
- **Numbered navigation:** badges over controls; references held locally ≤20 s; a numbered click always needs review with a preview and consumes the list.
- **Workflow replay:** templates rebound to the live control map each run, `expect`/`wait for` steps, a same-window invariant and a target re-check; sensitive steps always reviewed.
- **Latency:** speculative local transcription during the end-of-utterance pause so exact commands act without any model call; benchmarks published as raw JSONL with method notes.
- **Local servers** bind loopback on a random port and secret path, reject redirects and verify model metadata; custom gateways reject redirects, URL credentials and query strings, and changing the endpoint clears the stored key. Vision capability is probed with a tiny synthetic image before any real screen is sent.
- **Per-provider egress table:** exactly what leaves the machine for each connection.
- **Design system as code:** tokens → generated CSS, a screen catalogue with reference images, and a design-test ratchet.

### Strengths
- Rigorous consent and TOCTOU model; the "model can only add questions" invariant is simple and testable.
- Specific security documentation, including what the checks cannot catch.
- Local-first fast path removes the model from simple commands; real offline mode.
- Reproducible latency measurements.

### Weaknesses / Limitations
- Single-user client app: approvals are ephemeral, with no durable audit trail.
- Word-list classifier can be fooled by an innocuously labelled or unreadable destructive control (acknowledged).
- Very large main-process and i18n modules; guard logic relies on tuned pixel and timing thresholds — high regression risk.
- Primary display only; reduced capability on Wayland.

### Visible vs Hidden Metrics
- **Visible (all self-reported):** ~266 ms end-of-speech to scroll with zero model calls; ~1.1 s local pointing at 7/7 controls with a 2B vision model; correct handling of a mid-utterance screen change in 8/8 runs; many providers and languages.
- **Hidden:** per-OS accessibility and helper-process surface; empirically tuned timing constants; per-language word lists needing curation; many provider adapters drifting with upstream APIs; large auto-updates.
- **Weighing:** the guard's *invariants and UX rules* are cheap to adopt and high-value; its *native implementation* (drivers, word lists, timing heuristics) is expensive and platform-bound, and only pays off for a product that sends real input to a real desktop.

## AutoBot Comparison: the reference work → AutoBot

Scope (user focus): (1) the approval rules against AutoBot's approval gates, (2) re-checking the target before acting in the VNC and browser action paths, (3) a local fast path that skips the model for simple voice commands. All AutoBot facts below were read from `origin/main` at 113124f6ea on 18.12.2026. Code paths were traced statically; nothing was run.

### What We Already Do Better

| Area | AutoBot (evidence) | Reference work |
|---|---|---|
| Add-only approval | `chat_workflow/approval_baseline.py` `union_categories`, `with_baseline_categories`: a session or work item can only add categories; only an admin's SLM setting relaxes one, and an unreadable SLM keeps them all gated (fail closed). | The same "can only add a question" invariant, but per device and per user setting. |
| Approval bound to the exact call | `services/ai_line_enforcement.py:222` `shown_call_fingerprint`: an HMAC of the exact tool name and parameters that were shown; only a matching fingerprint satisfies line 2 (`:310`). | Bound to the step and its target picture, held in memory only. |
| Unknown tools | `ai_line_enforcement_test.py:301`: a tool no catalogue knows is HELD by default. | An unknown target asks. Same idea. |
| Durable trail and remote answer | `api/approval_gates.py` (create/approve/reject/comment/link) and `services/remote_approval.py`: persisted, auditable, answerable away from the screen. | Ephemeral, at the screen only. |
| Human takeover | `api/desktop_control_lock.py` `is_human_active` mutes `desktop_mouse_click_mcp`, `desktop_keyboard_type_mcp` and `desktop_special_key_mcp` (`api/vnc_mcp.py:474-560`) while a human holds the lock. | Stop or user input pauses input on the local machine. |
| Desktop actuation is a gated category | `autobot_shared/tool_catalogue.py:114,201` `DESKTOP_ACTION_TOOLS` under "desktop control" (#21920). | Clicks and typing are always reviewable. |

### What We Can Adopt

**A1. Re-check the target just before desktop input** (VNC/X11 path)
- Audit: `api/vnc_mcp.py:474-560` runs `xdotool mousemove x y click` or `type -- text` straight after the lock check. `api/vnc_host_actions.py:101` `_dispatch` sends the click, type or key over RFB with no frame read. `grep -nE 'grab_frame|screenshot' vnc_mcp.py vnc_host_actions.py` finds them only in the screenshot actions. The approval binds coordinates and text (`shown_call_fingerprint`), not what is under them, and an approval may be answered up to `APPROVAL_LIFETIME_SECONDS` = 3600 s later (`services/remote_approval.py:53`). So a click approved on one screen can land on a different one.
- Delta: when a desktop action is shown for approval, hash a patch of the frame around the target (or the whole frame for `type`/keys). Just before input, grab the frame again over the same RFB session and refuse with "the screen changed, observe again" if the patch differs beyond a small pixel tolerance. Never retry the click or typing automatically.
- Visible benefit: closes the time-of-check/time-of-use gap that a 1-hour approval window makes wide.
- Hidden cost: an extra frame grab per action (latency); pixel-tolerance tuning (a blinking cursor or a clock in the patch); flakiness on animated desktops.
- Verdict: **adopt-with-conditions**. Patch-only comparison with a tolerance, and an explicit refusal message, not a silent skip. Effort: moderate.

**A2. Bind index-addressed browser actions to the element, not the number**
- Audit: `autobot-browser-worker/element-index.js:101` `resolveElementByIndex` compares only the element *count*, and only if the caller passes `expected_element_count` (it is optional). The approval card fingerprints `{index: N}`, so the person approves "click index 7" without seeing which element it is.
- Delta: put each element's role and name (already collected at `element-index.js:63-66`) into the approved parameters. At action time, resolve the index and require the same role and name, plus the count check, which becomes mandatory. A mismatch refuses with "page changed, call browser_state again".
- Visible benefit: the person sees what they approve; a re-rendered page cannot redirect an approved click.
- Hidden cost: small. One more field in the tool schema and fingerprint, and the model must echo it.
- Verdict: **adopt**. Effort: trivial to moderate.

**A3. Escalate by consequence inside the browser category, add-only**
- Audit: "browser actions" (`tool_catalogue.py:81,198`) is all or nothing per tool. If an admin relaxes it in `chat.relaxed_approval_categories`, a click on an element named "Delete account" or "Pay now" runs unasked. `grep -rniE 'pay|purchase|delete account' autobot_shared/tool_catalogue.py services/ai_line_enforcement.py` finds no per-target classifier.
- Delta: a local, add-only escalation. If the target element's name matches a pay/delete/send/agree word list, or the target is unknown, hold the call even when its category is relaxed. Nothing the model or the page says can remove a hold.
- Visible benefit: relaxing browser approval stops meaning "every click, including the irreversible ones".
- Hidden cost: word lists per language need curation, and a page can label a button innocuously; this is an extra net, not a guarantee.
- Verdict: **adopt-with-conditions** for the browser path, where names exist. **Rejected by hidden metrics** for the VNC desktop path: AutoBot has no accessibility map there (`grep -rniE 'at-spi|atspi|pyatspi'` on main finds nothing), and building one is a large native surface for a server product. Effort: moderate.

### Defects found on the way (fix, not adopt)

**D1. An MCP bridge's approval gate accepts a model-supplied `approved: true`**
- `api/redis_mcp/router.py:144` skips its gate for `redis_delete` (`rbac.py:53`, admin access level APPROVAL_REQUIRED) when `args.get("approved")` is truthy. `chat_workflow/mcp_approval_message.py:40` tells the model to "retry with `approved: true` in the arguments", so a model can approve itself.
- Today this is covered by defence in depth only. `redis_delete` is in no approval category (`tool_catalogue.py:80` `DATA_WRITE_TOOLS` lists only `set_redis_value`), so the AI line holds it as an unknown tool and the person approves a fingerprint that includes `approved: true`. If anyone sets `redis_delete` to line 1, the model-settable flag becomes the only gate. Separately, the person is asked twice for one action.
- Fix: the bridge gate accepts only a server-stamped approval (the AI-line fingerprint already granted on this dispatch), never a parameter; delete the "retry with approved: true" instruction; put `redis_delete` in a category ("writing data" or "destructive operations").

**D2. The voice-command pipeline is unwired, and its one reader fails silently**
- `context_aware_decision/collectors/audio.py:34` imports `get_voice_processing_system` from `voice_processing_system`. `git grep -n 'def get_voice_processing_system' origin/main` finds no definition. The `ImportError` is caught by `except Exception` and logged at debug level (`audio.py:50-52`), so the audio collector always returns `[]`.
- `voice_processing/system.py:112` `process_voice_command` (pattern intents including click, type, open and scroll, with a `requires_confirmation` path) has no production caller; only tests import it (`tests/speech/voice_safety_gate_18640_test.py`).
- Fix: wire the accessor (define it in `voice_processing_system.py` or point the collector at the real singleton) and stop swallowing the import failure. Whether `process_voice_command` becomes a live entry point is decision D3.

### Gaps & Opportunities (prioritized)

1. **D1**: one model-settable self-approval path. Security, trivial.
2. **A2**: what the person approves is not what runs, on index-addressed browser actions. Trivial to moderate.
3. **A1**: a 1-hour approval window with no re-check before desktop input. Moderate.
4. **A3**: a relaxed browser category is blind to consequence. Moderate.
5. **D2**: unwired voice-command pipeline and a silent broken import. Trivial for the import.
6. **D3 (decided): local voice fast path.** The reference work's exact-command fast path (local STT, exact match, act with no model call) conflicts with the owner's voice "shape B": every turn cascades through the AutoBot agent (#22988). An agent-side short-circuit that keeps the AI line and the trail would be compatible. Visible: sub-300 ms for "scroll down". Hidden: a second command grammar to maintain next to the agent's tools, and per-language patterns. **Decided by the owner on 18.12.2026 (#23352): option 2, the agent-side short-circuit.** An exact built-in voice command skips the model call but is dispatched as an ordinary tool call, so the AI line, the approval trail and the control lock still apply. Implementation: #23354.

### Not adopted

- Approval timing rules (ignore input in the first 400 ms, scroll to the end before Allow, spoken "Allow"): they guard a local pop-up against stray input. AutoBot's cards are web and remote, with HMAC binding; low value.
- Never showing the model's own description in an approval: `tool_handler.py:1445` puts the model-supplied `description` into the terminal approval metadata. I did not verify whether the frontend renders it (`ChatMessageRow.vue` has no `description` reference). Leave it as an open question, not a finding.
- Per-provider egress table: AutoBot governs egress at the guarded fetch (core rule 8) and the gateway egress governor; a doc table adds nothing enforceable.

### Specific Code/Files Affected

| Item | Files | Change |
|---|---|---|
| D1 | `api/redis_mcp/router.py`, `chat_workflow/mcp_approval_message.py`, `autobot_shared/tool_catalogue.py` | Server-stamped approval instead of the arg; remove the self-approve instruction; categorise `redis_delete` |
| A2 | `autobot-browser-worker/element-index.js`, `autobot-browser-worker/playwright-server.js`, `chat_workflow/browser_tool_handler.py`, `api/browser_mcp.py` | Role and name in the approved params; identity check; mandatory count |
| A1 | `api/vnc_mcp.py`, `api/vnc_host_actions.py`, `api/vnc_rfb_client.py` | Patch hash at approval; re-grab and compare before input |
| A3 | `autobot_shared/tool_catalogue.py` or a new add-only escalation module beside `services/ai_line_enforcement.py` | Consequence word list on the element name; hold even when relaxed |
| D2 | `voice_processing_system.py`, `context_aware_decision/collectors/audio.py` | Define and wire the accessor; surface the failure |

### Verdict
Adopt the reference work's **rules**, not its native code: target re-checks (A1, A2) and add-only consequence escalation (A3) fit AutoBot's existing add-only, fingerprint-bound approval model, which is already stronger on trail and binding. The highest-value result is D1, a self-approval path the reference work's core invariant forbids. Confidence: high on D1, D2 and A2 (code read); medium on A1's practical impact (not measured on a live desktop).
