# Tiered MoE expert streaming for local inference

Research into a reference work: an open-source local inference engine that runs large mixture-of-experts models on consumer hardware by tiering weights across GPU memory, system RAM and NVMe storage.

## Source Analysis: the reference work

### What It Is

The reference work is an open-source (Apache-2.0) local LLM inference engine from a venture-backed vendor. It runs large mixture-of-experts (MoE) GGUF models on consumer machines by splitting the weights across GPU VRAM, system RAM and NVMe SSD. It ships as a desktop app, a headless CLI and a container image for the major desktop OSes and accelerators, and it exposes an OpenAI-compatible API. It is an early release line (0.3.x) under very active development.

### Architecture & Key Patterns

- **Three-tier MoE expert streaming:** VRAM holds the shared layers and the hottest experts, RAM holds the next tier and the SSD holds the rest. Upcoming experts are predicted and prefetched SSD → RAM → VRAM.
- **Direct, uncached, read-only SSD reads**, bypassing the OS page cache and swap.
- **Per-hardware kernel compilation** at model download time.
- **Speculative decoding on by default:** each model is paired with a drafter (MTP heads or a separate draft model).
- **KV memory management:** KV memory shrinks while sessions are idle, and concurrent agents share prefix caches.
- **One engine behind an OpenAI-compatible HTTP API.**

### Notable Implementation Details

- Expert prefetch prediction turns MoE sparsity into an I/O-scheduling problem: only the active experts need to be in fast memory per token.
- The KV and prefix-cache design targets multi-agent concurrency, where many agents share a system prompt.
- Speculative decoding is part of the model package, not a user setting.

### Strengths

- Runs MoE models far larger than VRAM at usable speeds on high-end consumer hardware.
- Any OpenAI-compatible client works as a drop-in.
- Fully local: no per-token cost and no data egress.

### Weaknesses / Limitations

- Decode speed is bound by storage bandwidth, and VRAM must still hold the active experts.
- Decode on mid-range GPUs is low, in the single-digit tok/s range for the larger models.
- Benchmarked configurations include 2-bit and lower quantizations, with no published quality impact.
- It only fits MoE models.
- The engine is young, so its API and formats may still change.

### Visible vs Hidden Metrics

- **Visible:** throughput per GPU and model, zero cost, local privacy. All figures are self-reported at default settings with 64k context and speculative decoding on. There is no independent run and no quality metric.
- **Hidden:** another runtime dependency with a young release line, per-host kernel builds, storage-bound latency, possible silent quality loss at very low-bit quants, debugging spread across three memory tiers, and a pipe-to-shell installer.
- **Weighing:** the throughput wins are real for single-user hosts with a fast GPU and NVMe running large MoE models. For a fleet needing predictable latency and quality, the hidden costs dominate. The transferable value is in the techniques (tiered expert offload, idle-session KV shrinking, shared prefix caches for concurrent agents) more than in the runtime itself.

## AutoBot Comparison: the reference work → AutoBot

The reference work is an inference **engine**. AutoBot is an agent platform that **consumes** engines: Ollama over HTTP, vLLM in-process (`llm_shared/providers/vllm.py:95-103`), and one generic OpenAI-compatible slot (`llm_shared/providers/custom_openai.py`). So the comparison asks two things: which engine techniques AutoBot's own code should own, and which it should leave to whatever engine it calls.

### What We Can Adopt

| # | Candidate | AutoBot target | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|

| A1 | Keep idle models resident, with a bounded idle timeout (the user-facing half of "shrink idle sessions") | `autobot_shared/chat_model_context.py` `chat_context_options` → `llm_shared/providers/ollama.py:133-137`, `llm_shared/ollama_helpers.py:54` | The `llm_keep_alive` setting exists (`autobot-slm-backend/api/llm_config.py:74,163,257,378`, default `10m`). A grep for `keep_alive`/`llm_keep_alive` across `autobot-backend` and `autobot_shared` *.py finds no reader. #21878 records a 74 s cold load after eviction. | Avoids cold loads; the admin's setting takes effect | One more option on every Ollama call, which must stay identical across callers or the runner is rebuilt (the same rule `chat_context_options` already enforces) | adopt | trivial |
| A2 | Shared-prefix KV reuse for concurrent agents | `llm_shared/providers/vllm.py:95-103`; prompt assembly `prompt_manager.py:347-348` | Partly exists. When this was written the `vllm_prefix_caching` setting (`config/defaults.py:209`) was never passed to `LLM(...)` (verified then: the call passed only model, tensor_parallel_size, gpu_memory_utilization, max_model_len, trust_remote_code, dtype, enable_chunked_prefill). Resolved in #18301: `llm_shared/providers/vllm.py:104` now passes `**optimization_engine_args(self.config)`, defined at `llm_shared/providers/vllm_engine_args.py:90-95`, which always sets `enable_prefix_caching` (read by `prefix_caching_enabled`, `vllm_engine_args.py:49`). Stable-prefix ordering is tracked in #17278 (a volatile memory block sits ahead of the stable prefix) and #16836 (prompt-cache layering contract). | Lower time to first token when many agents share one system prompt | Prompt layout becomes a performance contract, and a reordering silently loses the cache | adopt via the existing #18301 / #16836 / #17278; no new issue | moderate |
| A3 | A speculative-decoding drafter per model | `llm_shared/providers/vllm.py` | Exists as settings only: `speculation_*` in `config/defaults.py:199-205`. No provider reads them (grep of `llm_shared/providers/*.py`: 0 hits). Tracked in #14214. | Higher decode tok/s | Draft model VRAM, and a model-pairing matrix to maintain | adopt-with-conditions (vLLM only; Ollama has no such knob), via #14214 | moderate |
| A4 | Run large MoE models beyond VRAM by tiered expert offload | none (engine concern) | AutoBot's own layer-streaming path (`llm_shared/optimization/layer_inference.py`, `pipeline.py`) offloads layer by layer, not expert by expert. Its adapter is never registered (`lifespan.py` registers only the Ollama, OpenAI, Anthropic and Groq adapters), and it is already filed as non-functional (#13030, #13031, #13033, #17801). | Bigger models on lean hosts | Building expert prefetch in-house means engine-grade I/O scheduling, kernels and per-device testing, far outside AutoBot's scope | **rejected-by-hidden-metrics** for in-house work. Reach the capability by pointing the generic OpenAI-compatible slot at such an engine (config only, `providers/bootstrap.py:177`). | — |
| A5 | Per-hardware kernel compilation | none | Not present; it belongs to the engine | Faster kernels | Toolchain on every host, build failures per driver | **rejected-by-hidden-metrics** | — |

### What We Already Do Better

- **Provider abstraction with failover.** The engine exposes one local endpoint. AutoBot routes across a dozen providers with a fallback chain and failover policy (`llm_shared/fallback_chain.py`, `llm_shared/failover_policy.py`), so a slow or absent local engine degrades to another backend instead of failing.
- **Runner-stable option discipline.** `chat_context_options` (`autobot_shared/chat_model_context.py:125`) gives every caller the same `num_ctx`/`num_gpu`, so Ollama does not rebuild a runner per call. That is the consumer-side counterpart to the engine's KV management.
- **Engine-agnostic.** Because of the generic OpenAI-compatible slot, AutoBot can benefit from any such engine without coupling to one young release line.

### Gaps & Opportunities (by impact)

1. **Settings accepted but never consumed.** This is a class with at least three instances: `llm_keep_alive` (new, A1), `vllm_prefix_caching` (#18301, resolved: `vllm.py:104` and `vllm_engine_args.py:90-95` now pass it to `LLM(...)`) and `speculation_*` (#14214). Each one was an admin control that silently did nothing. Fix the class once: one issue lists the instances and adds a guard that every LLM setting has a reader.
2. **Only one OpenAI-compatible local slot.** You cannot run, say, Ollama for small models and a tiered-offload engine for a large MoE model side by side as two named local providers without code. This is a scope question to raise only if a second local engine is wanted.
3. **Context window from a static catalog** (#14029, 4096 fallback). An external engine plugged into the generic slot gets the wrong budget unless its context length is read from the server.

### Specific Code/Files Affected

- `autobot_shared/chat_model_context.py`: add `keep_alive`, sourced from the SLM setting, to the shared options (A1).
- `autobot-backend/llm_shared/providers/ollama.py:133-137`, `llm_shared/ollama_helpers.py:54`: receive it through `chat_context_options` and make no per-call edits (A1).
- `autobot-backend/llm_shared/providers/vllm.py:95-103`: pass `enable_prefix_caching` and, conditionally, a speculative config (A2, A3, under #18301 and #14214). Done for prefix caching and the speculative config in #18301: `vllm.py:104` spreads `optimization_engine_args(self.config)` (`vllm_engine_args.py:90-95`) into the `LLM(...)` call.
- `autobot-backend/prompt_manager.py`: stable-prefix ordering (A2, under #17278 and #16836).

## Linked issues

- #22809 bug(llm): operator LLM settings are saved but never consumed — keep_alive, vLLM prefix caching, speculative decoding (one class, one fix)
- #18301 bug(llm): the vLLM prefix-caching setting is never passed to the engine — the toggle has no effect (resolved: passed at `autobot-backend/llm_shared/providers/vllm.py:104` via `vllm_engine_args.py:90-95`)
- #14214 fix(llm): speculative decoding is an operator-facing config surface with no implementation — the API accepts it, nothing consumes it
- #16836 feat(llm): a written prompt-cache layering contract, enforced at assembly and observable when it regresses
- #17278 perf(chat): the volatile memory block is prepended ahead of the stable prefix, so every turn misses the prefix cache
