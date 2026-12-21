# Building targeted training environments from an agent's failures

Research note on a reference work: a vendor research group's loop that maps an agent policy's failures, has coding
agents build and review targeted tool-use environments in isolated containers, and retrains the policy with online RL.

## Source Analysis: the reference work

### What It Is
A loop that **improves an agent policy model's weights by building the training environments it needs**. Each iteration: analyse the policy's dev trajectories into a *behavior map* → plan environments targeting its weaknesses → have coding agents (a third-party coding-agent CLI in containers) build, review and probe those tool-use environments and tasks → train the policy with **online RL** (an open-source RL trainer and an inference server) on accepted tasks → evaluate on dev and feed back. Reported: +16.2 points average across three tool-use benchmarks for a 4B open-weight policy (also 8B and a 30B mixture-of-experts), over 10 rounds; a vanilla coding data agent stalls or regresses; joint training transfers to two unseen tool-use benchmarks. Requires a multi-GPU Linux machine.

### Architecture & Key Patterns
- **control/** — iteration loop (`loop.py`), planner (`planner.py` ~70 KB), builder/reviewer sessions (`world_agent.py`, `world_reviewer.py`, `environment_generation.py`), distribution of tasks (`distribution.py` ~56 KB), behavior probe, stage budgets, stage-aware resume, service recovery.
- **evolution/** — trajectory analysis into a behavior map ("complete-trajectory analysis followed by one shared, domain-aware merge tree"), evidence store, bounded merge, agent guides.
- **generation/** — environment runtime, episodes, rollouts, rubric and outcome rubric, final verifier, filter, acceptance.
- **lab/** — lab service, RL training, evaluation, benchmark adapters, serving.

### Notable Implementation Details
- **Credential isolation for agent containers:** all model requests go through a local forwarder; the API key stays in that process and is **never mounted into agent containers** (`container_transport.py`: each session gets only Unix sockets for its API and callback endpoints — no host network, credentials, Docker socket or public listener).
- **Generated code runs in networkless CPU containers, never on the host** (`behavior_probe.py`); no secrets, benchmark files or checkpoint paths mounted; only public model requests cross a bounded stdio relay.
- **Hardened container command** (`sandbox.py`): `--read-only`, `--cap-drop=ALL`, `no-new-privileges`, non-root uid, pids limit, tmpfs `/tmp`, read-only bind of the experiment root, a mode-000 tmpfs over the service directory, `timeout --kill-after`; ships its own seccomp profile.
- **Filter ledger** (`filter.py`): which tasks are kept and which traces are kept are two explicit decisions, both recorded — "what broke before was not that it changed, it was that nobody could see how much it cut".
- **Verifier calibration** (`verifier_calibration.py`): LLM-semantic checks are calibrated against the actual reward path only for checks the executable checks left undecided; already-decided checks are skipped.
- **Final verifier is programmatic by default, with no step credit** (`final_verifier.py`).
- **Evidence:** lossless, agent-visible evidence with stable citations and exact membership (`evidence.py`); bounded merge that limits inputs "without capping domains, truncating text or losing sources" (`bounded_merge.py`); coverage labels kept as hypotheses (`exposure.py`).
- **Operational durability:** stage limits persisted across service retries and controller restarts (`stage_budget.py`); stage-aware resume (`resume.py`); opt-in retry of the same stage after transient API outages (`service_recovery.py`).

### Strengths
- Clear causal loop from measured weaknesses to targeted training data.
- Unusually careful isolation of generated and agent-run code from credentials and the host.
- Honesty mechanisms: filter ledger, hypotheses labelled as such, lossless evidence with citations.
- Built for long, interruptible runs (resume, persisted budgets, outage retry).

### Weaknesses / Limitations
- Requires GPU RL training infrastructure (an inference server and an RL trainer), a specific third-party coding-agent CLI and Docker; heavy to reproduce.
- Small-model results only; checkpoints not yet released; 61 stars, early research code.
- Large modules (`planner.py` ~70 KB, `distribution.py` ~56 KB, `world_generation.py` ~42 KB).
- Results self-reported.

### Visible vs Hidden Metrics
- **Visible:** +16.2 points average for a 4B policy across three tool-use benchmarks; keeps improving over 10 rounds; transfer to unseen benchmarks.
- **Hidden:** (1) GPU training cluster and RL stack to operate; (2) every iteration builds and reviews environments with coding agents — large API spend; (3) gains are on benchmark-shaped tool-use tasks; (4) the trained policy is a model artifact to serve, version and evaluate.
- **Weighing:** only relevant to a team that trains its own agent models. For a platform that serves existing models, the separable value is in the engineering hygiene: credential-isolating model proxy for agent containers, networkless execution of generated code, hardened container flags, a filter ledger, executable-first verification, persisted stage budgets and stage-aware resume.


## AutoBot Comparison (origin/main c96e797788, 20.12.2026)

| Pattern | AutoBot today | Verdict |
|---|---|---|
| Train policy weights with online RL on generated environments | AutoBot serves existing models; no training stack | **Reject**: not a training platform |
| Credentials never enter agent containers; model calls via a host-side forwarder | Code-exec sandbox talks to a server-side stdio capability broker that re-validates every call against an allowlist and per-run budget (`secure_sandbox_executor.py:511-556`); no API key in any container env found | **Parity** |
| Hardened container flags | One shared home `autobot_shared/container_hardening.py`: cap_drop ALL, no-new-privileges, pids cap, read-only root, noexec tmpfs, no swap, `network_mode="none"` unless an audited reason names the workload (:170-196); used by the sandbox, task workspaces and the experiment runner (`runner.py:406`) | **Parity, stricter on network** (the reference work passes host networking) |
| Custom seccomp profile | Docker default profile; `security/docker_escape_flags.py:11` blocks `seccomp=unconfined` | **Reject**: little gain for its maintenance cost |
| Filter ledger: every keep/drop decision recorded | `skill_extractor.py:122` drops candidates under 0.6 confidence and logs only two counts; dropped candidates are not kept anywhere | **Gap**: part of #23492 |
| A failed step is never read as an empty result | `skill_extractor.py:128-134` catches `AIStackError` and every `Exception` and returns `[]`; the scheduler reads `[]` as "taught nothing", counts the conversation as processed and advances the cursor past it (`skill_distillation_scheduler.py:404-409`, `:331-334`). One model outage loses that conversation for good, which is the defect the scheduler's quarantine logic (#14247, #14255) was built to stop | **Defect**: #23492 |
| Executable checks decide first; the AI judge is calibrated only on what they leave open | The live eval classifies with programmatic checks and uses an optional pinned judge only for `unsupported_claim` (`eval/live_classify.py:128-143`, `eval/live_judge.py`); judge–human agreement is filed as #23466 | **Partly there**: comment on #23466 |
| Persisted stage budgets, stage-aware resume, outage retry | Not compared in this pass | **Did not look** |

## Linked issues

- #23492 bug(skills): a model error during skill extraction reads as 'nothing to learn' — distillation advances past the conversation for good, and dropped candidates go unrecorded
- #23466 feat(judges): no LLM judge is measured against people (comment: calibrate on judge-decided cases only)
