# Trial-backed refinement of agent scaffolding

Research note on a reference work: a vendor research group's framework that improves the files around a frozen model
(prompts, skills, scripts, subagents, hooks) per task, by trying edits on the task itself and keeping what the runs support.

## Source Analysis: the reference work

### What It Is
For each task the reference work runs the base agent, has an editor model draft two modified configurations, runs both on the same task, merges the supported edits into a final configuration, runs that, and delivers its output. After each task it stores the adopted configuration plus a lesson in a per-domain library that later tasks read. It uses no ground-truth feedback. Maturity: a paper-companion release that runs three benchmarks, with no adapter for a user's own tasks.

### Architecture & Key Patterns
- **Three separated axes:** the method, the agent framework being configured, and the benchmark, each behind its own interface.
- **Configuration as a file tree:** eight component types with an allow-listed path grammar per agent framework. A proposal is an edited directory; untouched files are inherited.
- **One improvement step:** `k` base runs, then one candidate about how the agent works and one about domain knowledge, each executed, then a merged version, also executed. A wide mode runs more candidates; a deep mode chains steps.
- **Enforced cost identity:** exactly 4k task executions and 3k editor sessions, checked by an assertion. Final selection and reflection are extra.
- **Library:** an index file plus, per task, the full configuration tree and a lesson file. Plain files, no embeddings.
- **Evidence as files:** sessions get a directory and a short pointer prompt, not an inlined transcript.

### Notable Implementation Details
- **Validate before spending:** a configuration is rejected before any run if a skill has no trigger line in the always-on text, a referenced script is missing, a script does not compile, hook configuration is malformed, or always-on text exceeds a cap. All problems are returned at once and fed back for a single retry.
- **Cost-ordered edit forms:** skill, script, subagent, hook, and always-on text last, because always-on text is paid for on every run. "Change nothing" is stated to be a valid answer.
- **Four-value edit verdict:** helped, hurt, no observed effect, confounded. "Confounded" is preferred when several components changed together or one run stands behind the difference. A lesson resting only on confounded rows must be narrowed or declined, and the library refuses an entry without cue, lesson and evidence.
- **Adoption is not evidence:** the chosen output does not show which edit worked, and rejected candidates count too.
- **Grader-leak tripwire:** every evidence directory is scanned by file name and content before a model sees it, and a hit raises rather than filters.
- **Blind selection:** candidate outputs are anonymized and shuffled with a stable seed.
- **Reuse identity:** a finished run is reused only if the configuration fingerprint and the task-input fingerprint match. Completion is an explicit marker, not the presence of output.
- **Imported facts are hypotheses:** anything copied from the library must be re-verified against the current task.

### Strengths
- Clean separation of method, agent framework and benchmark.
- Careful evidence discipline: confounding is named and declining to learn is allowed.
- Mechanical validation catches defects that would otherwise fail silently, such as a skill nothing triggers.
- Ablations cover each stage, and the authors publish regressions.
- Gains were also reported with the same model as editor and executor.

### Weaknesses / Limitations
- **The unmodified run is never eligible for delivery**, so a worse final cannot lose to the base run already in hand.
- **Selection is a known failure:** the authors report an output scoring 55 chosen over one scoring 95.
- **Wrong premises spread:** editor notes reach the merging session, and the authors report losses of 2–11 points from an incorrect early diagnosis.
- **Execution spend is not recorded** in the ledger, and there is no spend limit.
- **Weak isolation:** agents run with sandbox and approvals bypassed, open network access, and a blocklist for credentials, while model-written hooks execute.
- **No pinning:** a deployer cannot mark a safety rule as non-removable.
- **Library growth is unmanaged:** no consolidation, expiry or retrieval beyond an index.

### Visible vs Hidden Metrics
- **Visible (all self-reported, mean of three runs):** one step gains 1.2 to 11.8 points over the base configuration across three benchmarks and four model and framework pairs; a five-fold budget adds 2.6 to 6.7 more. Removing the library costs 1.8 to 3.1 points, removing the two-role split 2.9 to 3.7, removing the merge 1.6 to 1.9. In the improved configuration, skills carry the most value (−5.3 when removed), then scripts (−3.7), then prompt text (−1.5).
- **Hidden:**
  1. Cost per delivered answer is 4 executions plus 3 editor sessions at the smallest budget, and 20 plus 15 at the largest reported.
  2. The repeated-sampling baseline is defined with k executions, against 4k for the method.
  3. The main results use a stronger model as editor than as executor.
  4. Several single-step gains are close to the reported run-to-run spread.
  5. One independent port, on a different agent and other models, measured no gain (80 paired tasks, −0.013; 28 tasks chosen for headroom, −0.003). It is not a replication.
  6. Another user reports that all 30 of their reflections declined to record a lesson, so cross-task learning may rarely fire at the smallest budget.
  7. Editing with no trial runs and no library made results worse (73.4 to 63.2 on one domain). The trial runs carry the value, and they are the expensive part.
- **Weighing:** the full loop suits high-value, low-volume work with a clear deliverable and a weak base score. It does not suit interactive or high-volume work, where the cost multiplies and the gain is unproven near a strong baseline. The parts worth having without the loop are the pre-run validator, the confounded-aware lesson rule, the leak tripwire and the input-aware reuse check: small, deterministic and cheap.

## AutoBot Comparison: the reference work → AutoBot

Scope: four mechanisms (pre-run validator, lesson rule, leak check, reuse check). Read at `origin/main` `6aad3ee809`. Findings come from reading code; nothing was run.

**Verdict:** none of the four needs a new subsystem. Each is a small addition to an existing module, mostly under an open issue. The audit's main result is a defect class in AutoBot itself: three self-improvement paths score something that does not depend on the change being tested.

### What We Can Adopt

| Mechanism | Already exists (checked) | Missing delta | Benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|
| Lesson rule | `services/knowledge/analyzer_service.py`, `autonomous_loop.py`, `kb_synthesizer.py`, `services/autoresearch/knowledge_synthesizer.py`. #22279 plans admission, support and withdrawal | No effect verdict (helped / hurt / no observed effect / confounded) and no way to decline. Not in #22279 | Stops unsupported lessons from reaching prompts | Few lessons will qualify; an outside user of the reference work saw none stored in 30 tries | **Adopt**, as an addition to #22279 | moderate |
| Pre-run validator | `skills/validator.py` checks frontmatter, syntax and MCP start-up. #23482 adds an execution status; #23486 adds trigger and collision checks | `validate()` returns `tools_found` but never compares it with the manifest's declared `tools` | Catches a skill that advertises a tool it does not serve | Little; tool names must be normalised the same way on both sides | **Adopt** that one check, with #23482. Missing-script checks do not apply: a stored skill package is one SKILL.md and one Python file | trivial |
| Leak check | `knowledge/rag_benchmarks.py` raises on cross-split access. `eval/live_turn.py:161` sends only the golden's query. #23450 bars judge rationale from the skill optimiser's prompt | `agents/task_pattern_learner.py:263` puts the judge's rationale into the strategy-synthesis prompt. #23328 filters which outcomes are read, not this field | A learned strategy cannot imitate the judge's wording | Loses some explanatory signal | **Adopt with conditions:** one criterion and prompt test on #23328, no general scanner | trivial |
| Reuse check | `eval/live_run.py:43` fingerprints the corpus; `eval/compare.py:34` refuses reports whose pins differ | Pins do not record what was under test: no prompt, tool-catalogue, skill-set or code-revision fingerprint in `eval/*.py` | A before/after report can show that something changed, and what | Fingerprints change often, so they must be recorded and shown, not required to match | **Adopt with conditions:** record the fingerprint, with #20843. **Reject** reusing results: nothing is reused today, there are 3 goldens, and live turns vary between runs | moderate |

### What We Already Do Better
- **Comparability:** the eval refuses to compare reports with differing or missing pins, including judge, endpoint class and corpus content.
- **Held-out scoring:** the retrieval benchmark enforces its dev/test split at runtime.
- **Unmeasured is not a pass:** a failed judge makes the live run `not_run`.
- **Human control:** promotion in the retrieval loop defaults to off and to dry-run.

### Gaps & Opportunities

**1. Three improvement paths cannot measure their own change (highest impact).**

| Path | What is wrong | Reach today |
|---|---|---|
| Retrieval tuning loop, `services/knowledge/autonomous_loop.py:225-244` | Fetches K documents, reorders them by a constant positive multiplier, then scores all K. The set never changes, so precision@K is the same for every valid variant. Three of the four parameters are not read at all. No variant can win | Off by default (`services/rag_config.py:127`) |
| Prompt optimiser, `services/autoresearch/routes.py:334-376` | The benchmark accepts `prompt` but never uses it on the normal path; the rule-based generator returns the same hypothesis each time. Score differences are judge noise. The original prompt is never scored: the baseline starts at 0.0 (`prompt_optimizer.py:109,303`), so any positive score "wins" | Reachable by an admin through the start endpoint; the winner is reported, not applied |
| Code patch harness, `services/autoresearch/meta_eval_harness.py:202-248` | The patch is written to a new file name that no test imports, so the tests exercise the original module. Approval is also inverted: it is required at or above a pass rate of 0.1, while a patch with a lower non-zero pass rate is applied without it (`:167-178`), against the module's own safety note | No production caller found |

The unit tests replace the scorer or test run with a mock, so they do not see this.

**2. A null result is stored as a lesson.** With a healthy evaluator the loop's best delta is always 0. `autonomous_loop.py:639` raises it to 0.1 to pass the analyser's threshold, and the analyser then asks which patterns "led to a high-quality summary". Nothing marks the result as no effect. The floor was added so regressions could teach (#4794). Variants also change up to four parameters at once, so even a real difference would be confounded.

**3. Lesson scores are not quality measures.** Synthesis lessons use output length divided by input length (`kb_synthesizer.py:437`). Experiment insights use the model's own confidence (`knowledge_synthesizer.py:178`). Lesson injection is on by default (`services/rag_config.py:119`).

### Specific Code/Files Affected
- **Evaluators:** the three files in gap 1. Add one shared precondition: before spending, a loop shows that two deliberately different candidates produce different evidence, and it always scores the unmodified baseline.
- **`analyzer_service.py`, `autonomous_loop.py`:** store the effect verdict, remove the floor, and store nothing for no-effect or confounded runs.
- **`skills/validator.py`:** compare declared and served tools.
- **`agents/task_pattern_learner.py`:** drop the judge rationale from the prompt.
- **`eval/live_run.py`:** add the fingerprint of the system under test to the pins.

### Recommended order
1. Fix the evaluator defect class: #23831, one issue listing all three instances.
2. Add the effect verdict to #22279 and remove the null-result floor. It is of limited use until item 1 lands.
3. Small additions to #23482, #23328 and #20843.

## Linked issues

- #23831 bug(eval): three self-improvement loops score something that ignores the change under test, so no result means anything
- #22279 feat(knowledge): evidence-gated lessons — admission, support, withdrawal and a shadow mode (addition: effect verdict, no null-result lessons)
- #23482 fix(skills): validation reports a never-executed package as valid (addition: compare declared and served tools)
- #23328 feat(agents): learn only from externally verified outcomes (addition: no judge rationale in the strategy prompt)
- #20843 eval: live_replay_candidate is not implemented, so no harness change can be measured per local model (addition: record what was under test)
