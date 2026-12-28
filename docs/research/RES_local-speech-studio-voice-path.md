---
tags:
  - research
  - voice
---

# Local Speech Studio Patterns for the Voice Path

Source analysis of an open-source, local-first voice studio, and a comparison against AutoBot's voice path. The studio covers speech synthesis, voice cloning, text-described voice design, dubbing, dictation and transcription. It is copyleft-licensed and its default model weights are non-commercial, so only patterns can be reimplemented; no code is copied. Comparison base: `origin/main` at bec776be6c (2026-12-18).

## Source Analysis

### What It Is

The studio is a modular monolith: a FastAPI backend with about 50 routers that stay thin over about 150 service modules, an Electron/React desktop and web UI, and mobile previews. It is very active (created 2026-04, daily pushes) and ships for nearly every packaging channel.

### Architecture & Key Patterns

- **Engine adapter protocol:** every synthesis engine implements one narrow `generate()`, which returns mono audio plus its sample rate. Callers resolve the active engine and never import a concrete one.
- **Sidecar engine isolation:** an engine whose dependency pins conflict with the host runs as a long-lived child interpreter in its own virtualenv, speaking length-prefixed JSON over stdin/stdout. Subclasses override only the interpreter path and the launch module. Idle sidecars are reaped; unloads are refused while a sidecar is busy; an engine is exclusively locked while its files are removed.
- **One loaded-model lifecycle surface:** in-process models, diarization and sidecars are listed and unloaded through one module.
- **Speech-provider stance:** it exposes OpenAI-compatible speech and transcription routes (streaming raw PCM or SSE deltas), a WebSocket for live transcription, and a discovery document. Contract tests drive every route through the official OpenAI SDK. It is explicitly a provider; the caller owns turn-taking and the agent.

### Notable Implementation Details

- **Sentence chunker** for streaming synthesis. It is golden-fixture tested and handles abbreviations, decimals, URLs, ellipses and CJK/full-width terminators. The WebSocket reports time to first audio.
- **Server-side acoustic echo cancellation**, so dictating while the app plays audio does not transcribe the app's own voice. Browser echo cancellation was rejected as the default because its quality differs per platform.
- **CPU live dictation** with frame-level partials and silence endpointing.
- **Voice reference leases:** long renders hold the reference files they use; the cleanup sweep deletes only through a lease check under the same lock.
- **Graceful style degradation:** free-text style directions are filtered to the engine's closed tag vocabulary instead of failing the whole job.
- **Advisory memory budget:** it warns on low free memory but never refuses a load, because size estimates are unreliable.
- **Provenance:** an imperceptible neural watermark plus an optional audible signature; workflow outputs are re-marked as synthetic.

### Strengths

- Conflicting ML stacks coexist without containers, behind one API.
- An agent-ready provider surface pinned by SDK contract tests.
- Real-time voice details: sentence streaming, a first-audio metric, echo cancellation, endpointing.
- Operational hardening that grew out of issue history: leases, busy-guarded unloads, idle reaping, GPU self-tests.

### Weaknesses / Limitations

- Very large modules: the "uniform" adapter file is about 5,500 lines, with engine-specific branches inside it.
- Two or three overlapping ways to add an engine.
- Audio crosses process boundaries as serialized JSON.
- About 40 packaging workflows to maintain.

### Visible vs Hidden Metrics

- **Visible (self-reported):** very high star count for its age, hundreds of languages, dozens of engines, every platform. None of this was independently verified.
- **Hidden:** per-engine virtualenvs multiply disk use, the patch matrix and install failures. The sidecar protocol must stay compatible across engine versions. GPU and ROCm qualification is a standing operational load.
- **Weighing:** the patterns carry over cheaply. Adopting the engine zoo would bring its full hidden cost onto AutoBot operators.

## AutoBot Comparison

**Today's voice turn:**

1. Microphone capture in `autobot-frontend/src/composables/useVoiceConversation.ts` (Silero VAD / AudioWorklet VAD).
2. Walkie-talkie and full-duplex recognise with the browser `SpeechRecognition` when it exists (`useVoiceConversation.ts:414`). Only after a recognition `network` error (`:487-490`) do they fall back to a whole-clip `POST /api/voice/transcribe` (`autobot-backend/api/voice.py:524`), which runs in-process Whisper (`autobot-backend/media/audio/pipeline.py:153`); the Silero VAD path posts clips there directly (`:743`).
3. The transcript goes through the chat controller.
4. `_dispatchTranscript` (`useVoiceConversation.ts:536`) sends the resolved reply as ONE payload (`speak` at `:590`, or `speakStreaming` -> one `speak_sentence` at `useVoiceOutput.ts:1021-1033`) and does not call the sentence extractor; `extractCompleteSentences` (`autobot-frontend/src/utils/ttsSentences.ts:40`) is used by the chat stream (`ChatInterface.vue:1273`). The payload is streamed over `/api/voice/stream` (`autobot-backend/api/voice_stream.py:140`) → `autobot-backend/services/tts_client.py` → the TTS worker (`autobot-slm-backend/ansible/roles/tts-worker/templates/tts-worker.py.j2:554`).
5. Playback in `useVoiceOutput.ts`.

The alternative path is OpenAI Realtime (`useRealtimeVoice.ts`). The voice agent shape is the streaming cascade through the AutoBot agent (#22988); every item below supports it.

### What We Can Adopt

| # | Pattern | Already-exists audit | Benefit / hidden cost | Verdict | Home |
|---|---|---|---|---|---|
| A1 | Echo cancellation, noise suppression and gain control requested on every mic capture | All five `getUserMedia` audio calls pass `{ audio: true }`; `echoCancellation` has 0 matches | Fewer false barge-ins / behaviour varies per browser, so it needs an off switch | adopt, trivial | #23312 |
| A2 | Server-side reference-signal echo cancellation | Absent; needs a server mic channel | Same on every platform / DSP dependency and time alignment | only if A1 measures as insufficient, after #22986 | #22986 |
| A3 | Sentence boundaries that handle abbreviations, decimals, URLs and CJK | Regex `(?<=[.!?])\s+` splits "Mr. Smith" and never splits `。！？` | Prosody, CJK first-audio time / per-language rule table | adopt, moderate | #23313 |
| A4 | First-audio time from end of user speech | `tts_client.py:227` measures worker → client only | Makes the cascade latency measurable / one metric series | adopt, trivial | #21365 (comment) |
| A5 | One supervised speech-worker shape, idle reaping, busy-guarded unload | Whisper runs in the backend process | Fault isolation, memory returned / one venv per engine rejected | already tracked | #20096, #20097, #17778 |
| A6 | Provider for any OpenAI-compatible speech server | Recognition registry lists specific engines only; the HTTP synthesis routes already resolve a provider through the CapabilityRegistry (`api/voice.py:39-45`) while the WebSocket path calls `get_tts_client()` directly (`api/voice_stream.py:106`), so there is a seam to extend, not to create | Self-hosted servers plug in / egress through the guarded fetch, opt-in only | adopt, moderate | #23314, #23066 (comment) |
| A7 | Lease on voice references during synthesis | Delete paths `api/voice.py:409` and `tts-worker.py.j2:691` check nothing | No delete racing a render / small registry under the existing lock | adopt, trivial | #23315 |
| A8 | Clone-consent attestation and a synthetic-audio marker | `/clone-voice` (`api/voice.py:326`) is admin-gated only; no marker anywhere | Abuse resistance, provenance / a neural watermark adds latency and a model dependency | adopt consent + marker; watermark only after measurement | #23316 |

### Rejected by Hidden Metrics

- **An OpenAI-compatible speech server exposed by AutoBot.** AutoBot is the orchestrator, and no user path calls it as a speech provider. A public surface plus its contract tests would be cost without a consumer.
- **One virtualenv per engine and many engines.** The disk, patch-matrix and install-failure costs dominate; #17778 converges on fewer engines.

### What We Already Do Better

- Barge-in exists end to end (`api/voice_stream.py:226` plus the client `barge_in` message).
- The voice turn runs through the AutoBot agent (tools, memory, approvals); the reference is only a provider.
- STT, TTS and realtime provider registries already exist (`voice_processing/providers/registry_init.py`, `voice_processing/realtime/registry.py`).
- Realtime usage is metered (`services/voice_realtime_telemetry.py`, `services/voice_realtime_usage.py`).

## Linked issues

- #23312 feat(voice): mic capture never requests echo cancellation — the speaker's own voice can trigger barge-in
- #23313 bug(voice): speech sentence splitter cuts at abbreviations and never splits CJK replies
- #23314 feat(speech): no recognition provider for an OpenAI-compatible speech server
- #23315 bug(tts): deleting a voice can race a synthesis that is using it — no lease on voice references
- #23316 security(voice): voice cloning has no speaker-consent record and synthesized audio is not marked synthetic
- #21365 perf(voice): time-to-first-audio is unmeasured end to end, and seven waits on the path have no owner
- #20096 feat(speech): run speech inference in a supervised worker so faults and long jobs cannot stall the backend
- #23066 feat(voice): no provider seam for speech synthesis — cloud voices cannot be chosen per language
