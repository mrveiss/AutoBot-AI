# Verified-outcome learning

Research note: what an agent should learn from, and when. Studied source: a research perspective paper with an evaluation suite, about closed-loop learning in which an external verifier checks the model's proposals. Compared against AutoBot `main` on 2026-12-18.

## Source findings

The source paper says a model trained only on a fixed archive cannot learn processes the archive never recorded. Its fix is a closed loop: the model proposes something, an external verifier (a simulator or a formal checker) labels the proposal, and only those verified labels update the model.

Results that transfer to AutoBot (self-reported, not replicated):

- **Self-consistency is not evidence.** In an unverified majority-vote loop, the model's labels feed back into its own training. The model became much more overconfident (its negative log-likelihood more than doubled), and its error did not fall at all. The same loop using externally verified labels cut the error roughly eightfold.
- **A cheap oracle beats scale.** On a math benchmark, a model about 1/20 the size of a larger one picked the best of 8 samples with a symbolic checker, and it outscored the larger model's single greedy answer.
- **Shared and private learned state trade off.** A shared base collected about 4.6× more verified results than a frozen-retrieval arm, but private per-agent state predicted the target more accurately. Shared state gives breadth; private state gives accuracy.
- **Constraining adapters to new directions (orthogonal updates) improved calibration, not accuracy.** The constrained and unconstrained variants reached about the same frontier error.

Limits:

- The swarm results come from one seed.
- Every verifier is a cheap, deterministic simulator.
- Transfer outside domains that have such a verifier is listed as open.

**Hidden costs.** The mechanisms need a fast deterministic verifier, GPU time for in-loop fine-tuning, and many-agent coordination infrastructure. The principle needs none of these and costs almost nothing:

> Only externally verified outcomes may update learned state. Self-consistency is not evidence.

## AutoBot comparison

**Headline.** Every live AutoBot learning path learns from self-judged success: an LLM judge's verdict, `status == "completed"`, or "unknown criterion ⇒ met". None is gated on an outside check. The paper's self-judged loop grew overconfident and gained no accuracy, and AutoBot's learning paths have that same shape.

### What we can adopt

| # | Pattern | AutoBot target | Audit | Verdict | Effort |
|---|---|---|---|---|---|
| A1 | **Verified-outcome gate on learning writes.** Each outcome or strategy records `verification: external \| self`. Only `external` outcomes feed strategy synthesis and trajectory reuse. `self` outcomes are kept but quarantined, and never injected into prompts | `judges/task_outcome_judge.py:152` `_persist_outcome`; `agents/task_pattern_learner.py:222-230,346`; `chat_workflow/trajectory_context.py:157-172`; `memory/trajectory_store.py:179` | The outcome score is an LLM judgment (`task_outcome_judge.py:105-149`). Strategy confidence is the LLM's own figure (`task_pattern_learner.py:300`), and it alone decides use above 0.7 (`routing.py:101-145`, `orchestrator.py:792`). Chat trajectories rewarded by the same judge are re-injected at reward ≥ 0.7 (`llm_handler.py:323`). No external-verification field exists | **adopt.** Learning volume drops until A2 provides signals | moderate |
| A2 | **External signal sources for A1**, from three places: (a) workflow `structured_criteria` with exit-code or regex checks; (b) explicit user confirmation or a retry of a chat turn, used as the reward; (c) a tool result, such as a command exit code or a test run | `orchestration/success_criteria.py:158-186` (exists, never filled outside tests); `workflow_planning.py:452,505-513`; `stop_hook.py:97` | The checks exist but are never populated. The fallback treats an unknown criterion as met (`workflow_planning.py:511-512`), already filed as #17495 | **adopt-with-conditions**: lands after #17495. The planner must emit machine-checkable criteria | moderate |
| A3 | **Oracle-first best-of-k.** Rank candidates by a runnable check first (tests, schema validation, an exit code). Use the LLM judge only to break ties | `orchestrator.py:853-883` `_select_best_plan` (opt-in via `AUTOBOT_PLAN_BEST_OF_N_ENABLED`, default false, `ssot_config.py:109`) | Selection is the argmax of an LLM judge (`orchestrator.py:879-883`). The arbitrator (`judges/multi_agent_arbitrator.py:294`) and the subagent majority vote (`subagent_spawner.py:274-279`) are unwired. There is no oracle-based selection, and chat never dispatches `code_interpreter` (`catalogue_tool_handlers.py:31`) | **adopt-with-conditions**: only for task types that have a runnable check (code, structured output). Costs k× inference | significant |

### Rejected by hidden metrics

| Pattern | Why |
|---|---|
| In-loop fine-tuning with low-rank adapters | AutoBot never fine-tunes its LLMs: no adapter or trainer library is used anywhere. The only weight training is the code-completion model (`training/completion_trainer.py`). `LLM_FINE_TUNE` is only a capability name (`autobot_shared/plugin_sdk/capabilities.py:42`). Adopting this would need GPU training infrastructure and model versioning, and the source's own ablation found no accuracy gain from the constrained variant |
| Many-agent swarm on a shared blackboard | No blackboard exists: subagents return results to their parent only (`subagent_spawner.py:48-138`, unwired). `EVENT_STATE_DOCTRINE.md:55,59` makes agent-to-agent coordination an anti-goal of the event layer. The source's evidence is single-seed and depends on a simulator |
| Per-agent adapters on a shared base | The nearest equivalents are the per-agent backend override (`api/adapters.py:163-196`) and the install-wide personality profile (`personality_service.py:317`). Prompt-level per-user memory gives the same benefit without training |

### What we already do better

- **Corroboration before acceptance.** ClaimVerifier needs K sources from independent domains and sends any contradiction to human review (`claim_verifier.py:267`). It is off by default (`CLAIM_VERIFICATION_ENABLED`, `ssot_config.py:116`).
- **Cross-checks from different vendors.** Company OS findings combine verdicts from two vendors and never auto-pass when they disagree (`llc/services/findings_verify.py:184`).
- **Citation oracle.** The AC verifier checks an LLM's `file:line` citations against `origin/main` (`agents/ac_verifier.py`). It is unwired: `verify_and_post` has no callers.
- **Action safety.** A pre-action verifier panel gates tool calls in live chat (`pre_action_verifier_guard.py:235`, `tool_handler.py:2995`). The source has no layer like this.

### Evidence for existing issues

- #18075: `extract_facts_from_messages` is defined nowhere, yet `memory_tasks.py:69` calls it.
- #17495: an unknown success criterion counts as met.
- #18296: the RL router's `record_outcome` has no caller; the only mention is a docstring at `rl_router.py:91`.

## Linked issues

- #23328 feat(agents): learn only from externally verified outcomes — self-judged results never become strategies or prompt context (A1 + A2; blocked by #17495)
- #23329 feat(agents): pick best-of-k candidates by a runnable check first, LLM judge only as tie-break (A3)
- Evidence comments: #18075, #17495, #18296
