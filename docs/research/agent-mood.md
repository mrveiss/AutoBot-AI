# Agent mood layered on the personality base — research

**Source:** an open-source, MIT-licensed agent-avatar component (TypeScript/React, WebGL), studied 2026-12-19.
Owner steering: this functionality could be part of personality.

## Phase 1 — Source Analysis: the reference work

### What It Is
A UI component that renders an animated "face" for an AI agent. The host app drives it from events it already has: a **feeling** (a set of named feelings, or any point in a pleasure–arousal–dominance (PAD) space), an **activity** (idle / listening / thinking / speaking / working), **gestures** (named nods, tilts, glances), **gaze** at an on-screen element, and live **voice level** for speech motion. It also ships one model-callable tool, so the model itself picks its feeling as three PAD numbers plus an optional gesture. A very young, single-maintainer project, carefully documented.

### Architecture & Key Patterns
- Two layers: a framework-free core (state store, PAD maths, gestures, attention, rendering) and a thin UI-framework binding.
- **Store pattern:** an observable store holding a small, serialisable JSON snapshot (character, resting mood, current feeling + expiry, activity, form) that can be saved and restored.
- **Orthogonal channels:** feeling, activity, gesture, gaze and voice are set independently. "Thinking and curious at once" is explicit.
- **PAD model (Mehrabian):** named feelings are anchor points in the cube; any point renders as an inverse-distance-weighted blend of the anchor looks, and the nearest anchor names it.
- **Resting mood + hold:** a feeling decays back to a configurable baseline after a hold time. This is a baseline vs transient-emotion split.
- **Temperament:** attention dynamics as spring constants (notice, boredom, eye/head/body follow, blink gaps). Only one temperament ships.

### Notable Implementation Details
- **Model-facing tool design:** the tool description lists every anchor feeling with its meaning and coordinates as landmarks, so the model can place itself. The tool never throws; it tolerates JSON strings, numeric strings and missing fields, clamps out-of-range values, and returns a model-readable result line saying what was shown and, if a gesture was refused, why.
- **Activity-gated gestures:** which gestures are allowed depends on the activity (more while speaking, a few while listening, none while thinking). A small state machine guards what the model may request.
- **Anti-flicker:** the "working" look only appears after a short delay (~0.6 s), so brief tool calls don't flicker.
- **Voice level is out of state:** no listener churn per audio frame.
- Reduced-motion support and an accessible label.

### Strengths
- Clean separation of *what the agent feels* (model/app decides) from *how it looks* (component).
- PAD as a continuous, model-friendly interface: 3 numbers instead of an enum, and it blends rather than snaps.
- Robust, never-throwing model tool with informative results.

### Weaknesses / Limitations
- Bound to one UI framework + WebGL; AutoBot's frontend is Vue 3.
- Emotion is ephemeral UI state only: no persistence, no mood across sessions, and no link to personality beyond a single resting mood.
- Feeling-selection quality is entirely the model's. The source reports, without measurement, that low reasoning effort gave worse choices.
- Single motion temperament, not parameterised per character.
- Very young, single maintainer, API already broken once; large art-directed rendering code.

### Visible vs Hidden Metrics
- **Visible:** many feelings, gestures and characters, gaze, voice sync, a one-call agent tool, permissive licence, rapid early adoption (all self-reported or popularity; no independent evaluation).
- **Hidden:** framework mismatch (embed or port); WebGL on every chat view (GPU/battery, headless/kiosk failure modes); an extra tool call per turn (tokens, latency, tool-choice noise on small local models); emotional-UI trust questions; upstream churn.
- **Weighing:** the rendering is the visible win but carries the hidden costs. The transferable value is the model-side contract: PAD state, resting mood, decay, and an expression tool with activity-gated gestures. That contract is framework-free, small, and fits a personality system directly.

## Phase 2 — AutoBot Comparison (focus: personality), read against origin/main 2026-12-19

### Already-exists audit
| Looked for | Found |
|---|---|
| Personality model | `autobot-backend/services/personality_service.py` `PersonalityProfile`: tone, character_traits, operating_style, off_limits, custom_notes, voice_id(s), language_code. Rendered as **static prompt text** by `to_prompt_block()` (L73), injected at `chat_workflow/llm_handler.py:442-445` and `prompt_manager.py:1440`; drift check `chat_workflow/prompt_drift.py:98` |
| Profiles | `resources/personalities/{default,professional,rude}.json`; admin UI `autobot-slm-frontend/src/views/settings/admin/PersonalitySettings.vue` via `api/personality_proxy.py` |
| Agent affect / mood / PAD state | none: `git grep -i 'pleasure\|arousal\|valence\|\bmood\b'` gives no runtime state (only a prompt string in `image_analysis_agent.py:104` and a field name in `agent_orchestration/types.py:104`) |
| Sentiment | `agents/sentiment_analysis_agent.py` reads the **user's** sentiment, not the agent's own state |
| Activity state | voice only: `useVoiceConversation.ts` + `components/chat/VoiceStateRing.vue` (idle/listening/processing/speaking, a coloured ring). Text chat has no thinking/working state on an avatar. Company OS `protocols/agent_presence.py` is live status per agent (heartbeat/task), not expression |
| Model-callable self-state tool | the pattern exists: `agent_loop/think_tool.py` (a non-acting internal tool). No expression tool |
| Avatar | none in chat; `collaboration/PresenceIndicator.vue` is a presence dot |

### Owner decision (2026-12-19): personality is the base, mood changes
- **Personality** = the stable base: the profile (tone, traits, style, off-limits, voice) **plus its temperament**: a resting mood and how far and how fast mood may move from it (expressiveness, recovery time). Edited by admins, changes rarely.
- **Mood** = changing state layered on that base: a mood point that moves with events and always drifts back to the personality's resting mood. Never written back into the profile.
- So candidate #1 stays on the profile, as the base's anchor and bounds, and #2 is the mood itself. #3 (`express` tool) and #4/#5 are ways mood is set and shown, never a change to personality.

- **Mood drivers (owner, 2026-12-19):** (a) the model self-reports through the `express` tool; (b) task outcomes move it deterministically: tool success/failure, approval granted/denied, errors; (c) mood **persists across sessions** and decays slowly toward the resting mood. User sentiment is **not** a driver (not chosen).
- Consequence: mood is durable state, not session-only: stored per agent (or per user–agent pair, decided on #23439), with time-based decay toward the personality's resting mood, and a system of record named via `store_authority`.

### What We Can Adopt
| # | Candidate | Where | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|
| 1 | **Temperament baseline** in the profile: `resting_mood` as a PAD point (+ optional expressiveness 0–1) | `PersonalityProfile` + the 3 JSONs + PersonalitySettings.vue | Personality gets a felt baseline, not only prose; "rude" vs "professional" differ in affect as well as wording | Schema migration of stored profiles (additive field with a default, low) | **adopt** | trivial |
| 2 | **Mood state**: PAD point + timestamp, durable across sessions, decaying to the resting mood | new small module beside personality_service; state per `EVENT_STATE_DOCTRINE.md`, system of record via `store_authority` | Continuity of tone within and across conversations; one canonical state the UI and TTS read | A new durable state concept (doctrine review); scope per agent or per user–agent pair still to decide | **adopt** (owner 2026-12-19: persists across sessions) | moderate |
| 3 | **`express` tool** (PAD + hold; never throws; clamps; result line tells the model what happened) | `agent_loop/`, modelled on `think_tool.py` | Model-chosen affect; the robust tool-result design is reusable | Extra tool call per turn: tokens, latency, tool-choice noise on small local Ollama models; quality depends on model effort (source's own unmeasured claim) | **adopt-with-conditions**: opt-in per profile and off by default for small-model tiers; measure the call rate and cost before default-on | moderate |
| 4 | **Affect → voice prosody**: map the PAD point to TTS rate/pitch/energy | `resolve_voice_id` (`personality_service.py:348`) / TTS worker | Voice sounds like the mood; the shape-B voice cascade already routes through the agent | Depends on what the TTS engine exposes; may be a no-op on Pocket TTS | **adopt-with-conditions**: only if the engine supports it (check first) | moderate |
| 5 | **Unified activity channel** (idle/listening/thinking/speaking/working) for text chat too, generalising VoiceStateRing | frontend chat composables | One state model for voice and text; "working" during tool runs, with a short anti-flicker delay | Touches the chat stream events (doctrine) | **adopt** | moderate |
| 6 | **Rendered face** (WebGL character) | — | Delight, demo value | Framework mismatch (we're Vue), GPU cost on every view, immature single-maintainer upstream, art direction we don't own | **rejected by hidden metrics** for the dependency. If wanted later: our own lightweight Vue/CSS avatar (tint + eyes) reading #2/#5 | significant |

### What We Already Do Better
- Personality **content** is far richer: traits, operating style, off-limits, per-language voice, drift checking. The reference work has no personality beyond a resting mood and colours.
- Admin-managed, versionable profiles with reset-to-system and an RBAC-gated proxy. The reference has only in-memory presets.
- Voice state, i18n and theming tokens already exist; the reference has no i18n.

### Gaps & Opportunities (by impact)
1. Personality is **static prompt text only**: no state that changes within a conversation (#1 + #2).
2. No model-driven self-expression channel (#3).
3. Text chat has no visible agent activity state (#5).
4. Affect never reaches the voice (#4).

### Specific Code/Files Affected
- `autobot-backend/services/personality_service.py` — `resting_mood`/`expressiveness` fields; prompt block mentions the baseline
- `autobot-backend/resources/personalities/*.json` — defaults per profile (professional ≈ calm, default ≈ neutral-warm, rude ≈ disdainful)
- `autobot-slm-frontend/src/views/settings/admin/PersonalitySettings.vue` + `usePersonality.ts` — edit the baseline
- new `autobot-backend/agent_loop/express_tool.py` (shape of `think_tool.py`) + a durable mood-state module
- `autobot-frontend/src/components/chat/VoiceStateRing.vue` / `useVoiceConversation.ts` — generalised activity + mood tint
- TTS path via `resolve_voice_id()` for prosody (conditional)

## Linked issues

- #23437 umbrella(personality): agent mood layered on the personality base
- #23438 feat(personality): temperament on the profile — resting mood, expressiveness, recovery
- #23439 feat(personality): durable per-agent mood state with decay to the resting mood
- #23440 feat(agent-loop): express tool — the model self-reports its mood
- #23441 feat(personality): task outcomes move the mood (tool ok/fail, approvals, errors)
- #23442 feat(chat): current mood in the prompt next to the personality block
- #23443 feat(chat-ui): one activity state for text and voice, plus a mood tint
- #23444 feat(voice): mood shapes TTS prosody (if the engine supports it)
