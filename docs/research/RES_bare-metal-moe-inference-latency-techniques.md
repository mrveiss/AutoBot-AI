# Bare-metal MoE inference: latency and memory techniques

## Source Analysis: the reference work

### What It Is
A single-author demo of a bare-metal LLM runtime. A program of about 10 KB, written in assembly, boots a low-power ARM single-board computer with no operating system. It runs a pruned 30B-class mixture-of-experts model as a chat terminal at a few tokens per second. It is a hobby/demo project, weeks old; every figure below is self-reported on one device.

### Architecture & Key Patterns
- One static binary with a self-unpacker. Weights are read from a raw block device with no filesystem.
- Polled drivers, no interrupts.
- A tokenizer, attention+MoE layers and a vocabulary-restricted output layer in hand-written kernels.
- The model file carries everything the engine needs (dimensions, vocabulary, merges, chat template, precomputed system-prompt KV), so the engine is generic over one model family.

### Notable Implementation Details
- **Frequency-based expert pruning:** keeps the most-routed experts per layer, as measured on a chat calibration set. Perplexity is +13% at 80 of 128 experts, +29% at 64 and +79% at 48.
- **Quantized kernels that never dequantize** 2–3-bit weights into memory. Activations are quantized the way the reference engine does it, so output is checked **token for token** against that engine.
- **int8 KV cache with per-head scales:** perplexity 6.70 vs 6.75 at full precision.
- **Prefill while the user types:** text pieces that stay stable under appending run through the model between keystrokes, and backspace rolls back the KV position. Experts the partial question routes to are prefetched.
- **Precomputed system-prompt KV** shipped with the model.
- **Memory-bandwidth roofline:** about 1.1 GiB is read per token against a measured 3.5 GB/s gives a ceiling of 3.2 tok/s. The engine reaches 83% of it, and raising the clock did not change speed.

### Strengths
- Measured trade-offs: an ablation per change, a roofline budget and a bit-exact reference oracle.
- Latency hidden behind user input.

### Weaknesses / Limitations
- 2,048 context, ASCII-only output, greedy decoding only, one model, no networking.
- The expert pruning is biased to its calibration domain.
- Assembly ties it to one microarchitecture.
- Its comparison with a mainstream engine on the same device is estimated, not measured.

### Visible vs Hidden Metrics
- **Visible:** a tiny binary, a 30B-class model on a low-power board and a fast boot. All self-reported.
- **Hidden:** a hand-written kernel per microarchitecture; no OS isolation; a domain-biased expert set.
- **Weighing:** the runtime cannot be adopted. The latency and memory techniques transfer.

## AutoBot Comparison: the reference work → AutoBot (focus: local inference)

Audited against `origin/main` @ 3e06fbc5de. It complements [[RES_tiered-moe-expert-streaming-local-inference]], which already covers keep_alive, prefix-cache reuse, speculative decoding and in-house expert offload (#22809).

### What We Can Adopt

| # | Candidate | AutoBot target | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|
| A1 | Warm the stable prompt prefix (system prompt + committed history) while the user composes | `autobot-frontend/src/components/chat/ChatInterface.vue` → a warm route → `autobot_shared/chat_model_context.py` `chat_context_options` | Absent. Typing state is UI-only (`ChatInterface.vue:649`, `ChatInputStatusBar.vue:23`). `api/cache_management.py:207` warms Redis, not the model. The prefix is not yet stable (#17278) | Lower time-to-first-token on local models | GPU prefill per abandoned compose; contention for parallel slots (`ollama.service.j2:30`); the draft text must not be sent (warm committed history only); options must match the real request (#21878) | **adopt-with-conditions**: prefix-only, debounced, after #17278 and #22809 | moderate |
| A2 | MoE active-vs-total parameter awareness: memory follows total parameters, speed follows active bytes per token (roofline) | `llm_shared/optimization/model_inspector.py`; `utils/model_optimization/model_selection.py:48` | Partial. MoE is classified (`model_param_registry.py:76,120`), but there is no active-parameter or experts-per-token field (0 grep hits in `model_inspector.py`). Ranking uses observed tok/s only (`performance_tracking.py:82-138`), with no prior before samples exist | Correct cold-start ranking of sparse MoE models on lean hosts | Bandwidth per host has to be measured; the estimate is a ceiling; config field names vary by family | **adopt-with-conditions**: cold-start prior only | moderate |

### What We Already Do Better / Already Have
- Quantized KV cache on Ollama hosts: `llm_kv_cache_type: "q8_0"` with flash attention (`autobot-slm-backend/ansible/roles/llm/defaults/main.yml:95`, `templates/ollama.service.j2:33-36`). The reference work's int8 KV result supports this default.
- A reference-parity oracle for the in-house layer engine is specified in #13036 (token-for-token against a `transformers` reference).
- Precomputed prefix KV is covered by #22809, #16836 and #17278.
- An engine-agnostic provider layer with fallback and failover.

### Rejected by hidden metrics
- **Frequency-based expert pruning:** quality loss, and the pruned set is biased to its calibration language and domain, while AutoBot serves multilingual users. It also creates a custom model artifact per upstream release.
- **Hand-written kernels, a bare-metal runtime, in-engine expert prefetch:** engine work, consistent with the prior verdict. The in-house layer engine is already tracked as non-functional (#13030).
- **Greedy-only decoding:** a demo constraint.

### Gaps & Opportunities
1. A1: the largest perceived-latency win, after #17278 and #22809.
2. A2: matters once MoE models are the local default.
3. Unverified: `llm_shared/hardware.py:169` sizes models at fp32; whether that misroutes quantized models to CPU was not checked.

### Specific Code/Files Affected
- `autobot-frontend/src/components/chat/ChatInterface.vue`, a new warm route, and `autobot_shared/chat_model_context.py` (A1).
- `autobot-backend/llm_shared/optimization/model_inspector.py` and `autobot-backend/utils/model_optimization/model_selection.py` (A2).

## Linked issues

- #22822 perf(chat): warm the stable prompt prefix on the local model while the user composes
- #22823 perf(llm): rank sparse MoE models by active parameters, with a bandwidth prior until speed samples exist
