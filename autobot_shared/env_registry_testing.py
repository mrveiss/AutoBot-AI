# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Testing-only AUTOBOT_* environment variable registrations.

Split out of ``env_registry.py`` to keep that file under its grandfathered
file-size ceiling (#14236) while making room to register a new "terminal"
component variable there (#14961) — ``env_registry.py`` was already at its
ceiling with no slack for either addition. This is the one "testing"-component
entry that lived at the tail of that file; relocated verbatim rather than
merged into ``env_registry_terminal.py`` so neither sibling file mixes
unrelated components (see ``env_registry_ai.py``'s docstring for the same
reasoning).

Registration contract (import side effect, ordering): see ``env_registry`` (#16415).

The ``AUTOBOT_EVAL_*`` entries (#20843) are the live-eval harness's: a harness that tests the product, so they
live with the testing registrations rather than costing ``env_registry.py`` an import line it has no room for.

Closes GH#7081.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_IMPORT_HERMETICITY_WORKERS",
        type=int,
        default=3,
        description=(
            "Probe interpreters the import-hermeticity sweep runs at once (#23614, "
            "repo_tests/_import_hermeticity_scope.py). Kept low: a probe that outlasts its "
            "timeout under contention is recorded as a failure. Values below 1 mean 1."
        ),
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LIVE_PROBE_TIMEOUT_SECONDS",
        type=float,
        default=1.0,
        description=(
            "Seconds a test's live-service precondition probe waits for a TCP connect "
            "before reporting the service as absent and skipping "
            "(autobot_shared/live_service_probe.py, #14930). Short by default: a "
            "refused loopback connect returns immediately, and this runs once per "
            "endpoint per process. Raise it when probing a fleet host across a link "
            "slow enough that a live service could be mistaken for a missing one."
        ),
        component="testing",
        range=(0.1, 60.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LIVE_TESTS",
        type=bool,
        default=False,
        description=(
            "Opt a test run into driving live AutoBot services (#19479). Without it, every "
            "test that calls require_live_endpoint (autobot_shared/live_service_probe.py) "
            "skips, even when a service is listening: on a machine that also runs an "
            "install, the configured URL is the user's live system, and some of these tests "
            "write to it (knowledge-base decisions). Set it only for a run whose target is a "
            "stack you mean to test."
        ),
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TEST_TOKEN",
        type=str,
        default="",
        description=(
            "Login token a live test sends as its bearer credential (#23767): the `token` that "
            "POST /api/auth/login returns. Tests that need it skip while it is unset. Set it for "
            "one run in the shell; never store it in an env file."
        ),
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PREPUSH_ALLOW_UNRUNNABLE",
        type=bool,
        default=False,
        description=(
            "Set to 1 to let `git push` proceed when any pre-push gate COULD NOT RUN, i.e. cannot "
            "produce a verdict here. Examples: pytest on a sub-floor interpreter "
            "(autobot_shared/poll_loop_scheduler.py refuses to import below Python 3.11, taking whole pytest groups "
            "down at collect time; the platform floor and CI are 3.14), or vitest handed a file it "
            "does not collect, such as a Playwright spec under tests/ before #18694's root filter "
            "is installed. Distinct from AUTOBOT_PREPUSH_ALLOW_TIMEOUT, which covers a "
            "check that started and ran out of time. Neither is a substitute for --no-verify: both "
            "switch off exactly the one check that could not produce a verdict and leave every "
            "other hook blocking (#16230)."
        ),
        component="tooling",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PREPUSH_ALLOW_TIMEOUT",
        type=bool,
        default=False,
        description=(
            "Set to 1 to let `git push` proceed when a pre-push check DID NOT RUN because it timed "
            "out. Predates the registry requirement and was never registered, which is how the "
            "same omission reached AUTOBOT_PREPUSH_ALLOW_UNRUNNABLE above -- registered here "
            "alongside it rather than left as the next reviewer's finding (#7081, #16230)."
        ),
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PREPUSH_TYPE_CHECK_TIMEOUT",
        type=int,
        default=450,
        description=(
            "Seconds the pre-push gate allows vue-tsc per frontend project. vue-tsc checks the "
            "whole project whatever the changeset (111 s idle, ~294 s under load measured), so "
            "the budget is project-sized, not changeset-scaled. A non-integer or zero value falls "
            "back to 450 with a warning; capped at the hook's MAX_BUDGET (#18578)."
        ),
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PREPUSH_PYTEST_WORKERS",
        type=int,
        default=4,
        description=(
            "Number of pytest-xdist workers the pre-push gate runs the selected tests with "
            "(`-n N --dist loadscope`). 0 runs serially. A non-integer or negative value falls "
            "back to 4 with a warning. Capped (never `-n auto`) because the dev box runs many "
            "parallel sessions at load 20-30; the budget uses the per-file cost of the mode "
            "actually chosen (#17451)."
        ),
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_UPSERT_COMMENT_TIMEOUT",
        type=float,
        default=30.0,
        description=(
            "Seconds each GitHub API call made by the shared sticky-PR-comment action waits before "
            "giving up (.github/actions/upsert-pr-comment/upsert_pr_comment.py, #12984). A value "
            "that is not a finite number above zero is rejected with a warning and the default is "
            "used, since 0, NaN and a negative would mean no timer or an expired one."
        ),
        component="tooling",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_GITHUB_API_TRANSIENT_RETRIES",
        type=int,
        default=3,
        description=(
            "How many times the one GitHub client for the CI pipeline scripts retries a transient 502, 503 or "
            "504, or a transport failure with no answer, on an idempotent request before returning the last "
            "answer (pipeline-scripts/github_api.py, #22800). Clamped to 0..10; 0 disables the retry."
        ),
        component="tooling",
        range=(0, 10),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_GITHUB_API_TRANSIENT_BACKOFF_SECONDS",
        type=float,
        default=1.0,
        description=(
            "Seconds the GitHub client waits before its first transient-failure retry; each later retry "
            "doubles the wait, capped at 30 seconds (pipeline-scripts/github_api.py, #22800). Clamped to 0..30."
        ),
        component="tooling",
        range=(0, 30),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REQUIRE_REAL_TORCH",
        type=bool,
        default=False,
        description=(
            "Set to 1 to make the real-torch oracle tests under "
            "autobot-backend/llm_shared/optimization fail, instead of skip, when torch is "
            "a stub (meta_eviction_equivalence_test.py, #13049). Set by the "
            "llm-optimization-real-torch CI job so a broken torch install cannot pass silently."
        ),
        component="testing",
    )
)

# --- machine-wide queue for heavy local work (#20518, repo_tests/machine_slot.py) ---
for _name, _type, _default, _description in (
    ("AUTOBOT_MACHINE_SLOTS", int, 2, "How many heavy local runs (hooks, floor checks, big pytest runs) go at once."),
    (
        "AUTOBOT_MACHINE_SLOT_MAX_LOAD",
        float,
        14.0,
        "The pre-push queue takes no slot while the 1-minute load average is at or above this (#21098).",
    ),
    (
        "AUTOBOT_MACHINE_SLOT_LOADAVG",
        str,
        "/proc/loadavg",
        "File the pre-push queue reads the 1-minute load average from; tests point it at a fake (#21098).",
    ),
    (
        "AUTOBOT_MACHINE_SLOT_REPORT",
        float,
        60.0,
        "Seconds between 'still queued' lines while waiting for a machine slot.",
    ),
    ("AUTOBOT_MACHINE_SLOT_POLL", float, 5.0, "Seconds between attempts while queued for a machine slot."),
    (
        "AUTOBOT_MACHINE_SLOT_UPTIME",
        str,
        "/proc/uptime",
        "File the pre-push queue reads its clock from; an unreadable path forces the SECONDS fallback (#21905).",
    ),
    (
        "AUTOBOT_MACHINE_SLOT_DIR",
        str,
        "",
        "Directory of the slot lock files; empty means the user's runtime directory.",
    ),
    ("AUTOBOT_MACHINE_SLOT_HELD", str, "", "Set by a holder so its child processes do not queue for a second slot."),
    ("AUTOBOT_MACHINE_SLOT_BIG_RUN", int, 100, "Tests in a non-xdist pytest run at which it queues for a slot."),
):
    register_env_var(
        EnvVarSpec(name=_name, type=_type, default=_default, description=_description, component="testing")
    )

# Remote test node (#20935): where the pre-push fast guards and a train's suite run when a node is configured.
# Values are per-machine settings and never committed; tools/remote_test_node/run.py reads them.
_NODE = "tools/remote_test_node/run.py"
for _name, _type, _default, _desc, _range in (
    (
        "AUTOBOT_TEST_NODE_HOST",
        str,
        "",
        f"Address of the remote test node ({_NODE}); empty means not configured, so runs stay local.",
        None,
    ),
    ("AUTOBOT_TEST_NODE_USER", str, "", "SSH user on the remote test node.", None),
    (
        "AUTOBOT_TEST_NODE_SSH_KEY",
        str,
        "",
        "Path to the SSH private key for the test node; the key itself stays in the secrets manager or key file.",
        None,
    ),
    ("AUTOBOT_TEST_NODE_PORT", int, 22, "SSH port of the remote test node.", (1, 65535)),
    (
        "AUTOBOT_TEST_NODE_ENABLED",
        str,
        "1",
        "0 turns the remote test node off even when it is configured; runs stay local.",
        None,
    ),
    (
        "AUTOBOT_TEST_NODE_SLOTS",
        int,
        3,
        "Jobs the remote test node runs at once (a counting lock on the node). Default 3, measured on a "
        "12-core, 14 GB node: 3 jobs of the fast-guard suite at 2 workers each took 2.3x one job's wall time "
        "(209 s against 89 s) at peak load 8.6 "
        "and a 6.0 GB memory low-water; 4 jobs at 4 workers each left 0.85 GB free. Re-measure on different hardware.",
        (1, 12),
    ),
    (
        "AUTOBOT_TEST_NODE_WORKERS",
        int,
        2,
        "pytest-xdist workers per remote job (-n). Default 2, measured: one job took "
        "104 s at 1 worker, 89 s at 2, 114 s at 4 and 136 s at 8, so more workers add load without finishing sooner.",
        (1, 12),
    ),
    (
        "AUTOBOT_TEST_NODE_TIMEOUT",
        int,
        600,
        "Seconds a remote job may run before the node stops it and removes its checkout.",
        (30, 3600),
    ),
    (
        "AUTOBOT_TEST_NODE_CONNECT_TIMEOUT",
        int,
        10,
        "Seconds to wait for the node's SSH connection before falling back to local.",
        (1, 120),
    ),
    (
        "AUTOBOT_TEST_NODE_BASE",
        str,
        ".autobot-test-node",
        "Directory on the node (relative to its home) holding the mirror, venv, slots and runs.",
        None,
    ),
    (
        "AUTOBOT_TEST_NODE_SSH_BIN",
        str,
        "ssh",
        "The ssh executable used to reach the node (tests substitute a stand-in).",
        None,
    ),
    (
        "AUTOBOT_TEST_NODE_KNOWN_HOSTS",
        str,
        "",
        "Path to a known_hosts file that pins the test node's host key. Set: the connection is made with "
        "StrictHostKeyChecking=yes against that file only. Empty: the key is trusted on first use "
        "(StrictHostKeyChecking=accept-new) and later changes are refused.",
        None,
    ),
    (
        "AUTOBOT_TEST_NODE_UV_VERSION",
        str,
        "0.9.0",
        "Version of uv that --provision installs from PyPI on the node when the base has no Python at the floor.",
        None,
    ),
    (
        "AUTOBOT_TEST_NODE_PIP_VERSION",
        str,
        "25.3",
        "Version of pip that --provision upgrades the node's venv to before installing the test requirements.",
        None,
    ),
):
    register_env_var(
        EnvVarSpec(name=_name, type=_type, default=_default, description=_desc, component="testing", range=_range)
    )

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVAL_ALLOW_REMOTE_PROVIDER",
        type=bool,
        default=False,
        description=(
            "Let the live eval (`python -m eval.run --live`) run against a provider or endpoint that is not "
            "local-only (#20843). Off by default: the run is refused (exit 2) before any prompt leaves, and the "
            "report stamps `local_only` so a remote run can never pass for a local one."
        ),
        component="eval",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVAL_LIVE_TIMEOUT_S",
        type=float,
        default=300.0,
        description=(
            "Seconds one live-eval turn (one golden, one repeat) may run before it is recorded as a "
            "`loop_stall` failure (#20843). Stamped in the report, because two runs with different "
            "timeouts are not comparable."
        ),
        component="eval",
        range=(10.0, 3600.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVAL_JUDGE_MODEL",
        type=str,
        default="",
        description=(
            "Model pinned for the optional response judge that backs the `unsupported_claim` category of the "
            "live eval (#20843). Empty means no judge: the category then rests on the grounding signal alone."
        ),
        component="eval",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVAL_WORKSPACE_ROOT",
        type=str,
        default="",
        description=(
            "Directory under which each live-eval run gets its own throwaway workspace (#20843). Empty means "
            "the system temporary directory. The workspace is removed when the run ends."
        ),
        component="eval",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_EVAL_SUBSTANTIVE_MIN_WORDS",
        type=int,
        default=12,
        description=(
            "Words an answer needs before the live eval treats it as a claim that must be grounded (#20843). "
            "A shorter answer (a refusal, an acknowledgement) is not an unsupported claim, and fails its "
            "golden's content criteria instead."
        ),
        component="eval",
        range=(1, 500),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TEST_DRAIN_SECONDS",
        type=float,
        default=10.0,
        description=(
            "Seconds repo_tests._hang_guard waits for a killed test subprocess's output to drain "
            "before closing its pipes and reaping it anyway. Bounds the case where a descendant "
            "that left the process group keeps the pipe open (#21862)."
        ),
        component="testing",
        range=(1.0, 300.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TEST_STALL_SECONDS",
        type=float,
        default=120.0,
        description=(
            "Seconds a CPU-bound test subprocess may go without consuming ANY CPU time before "
            "repo_tests._hang_guard declares it hung and kills it. Progress, not wall-clock: a "
            "process that is merely slow because the host is loaded keeps accruing CPU time and is "
            "never killed, which a fixed `subprocess.run(timeout=N)` cannot tell apart from a hang "
            "(#21862, #21910)."
        ),
        component="testing",
        range=(5.0, 3600.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TEST_CPU_BUDGET_SECONDS",
        type=float,
        default=900.0,
        description=(
            "Ceiling on the CPU seconds (user+system, children included) a CPU-bound test "
            "subprocess may consume under repo_tests._hang_guard before it is killed as a runaway. "
            "CPU time does not stretch with host load, so unlike a wall-clock timeout this budget "
            "is the same on an idle box and at load 30 (#21862, #21910)."
        ),
        component="testing",
        range=(10.0, 7200.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKER_RSS_TOP_N",
        type=int,
        default=15,
        description="How many test modules per pytest worker the worker RSS report keeps, ranked by growth (#23021).",
        component="testing",
        range=(1, 200),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WORKER_RSS_CRASH_TAIL",
        type=int,
        default=3,
        description="How many trailing report lines of a crashed xdist worker the controller prints (#23021).",
        component="testing",
        range=(0, 50),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PROJECT_ROOT_FIXTURE",
        type=bool,
        default=False,
        description=(
            "Set to 1 by a test fixture whose AUTOBOT_PROJECT_ROOT names a checkout-shaped throwaway "
            "tree on purpose (#18101). Without it, an override naming a different checkout than the "
            "one running raises ProjectRootOverrideMismatch (autobot_shared/paths.py), because every "
            "guard would otherwise sweep that other checkout and pass without reading this one."
        ),
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_STUB_TABLE_TIMEOUT",
        type=int,
        default=600,
        description=(
            "Seconds the stub-vacuity guard waits for its fresh interpreter to import conftest and dump the "
            "stand-in module table (testkit/stub_table.py, #23531). Raise it on a slow CI host."
        ),
        component="testing",
        range=(10, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PR_BODY_GH_TIMEOUT_SECONDS",
        type=int,
        default=120,
        description=(
            "Seconds scripts/validate_pr_body.py waits for `gh pr view` before reporting the lookup as failed "
            "(exit 2, the body not judged) rather than as a bad body (exit 1), so the pre-push hook can tell the "
            "two apart (#23513). Clamped to at least 1."
        ),
        component="tooling",
        range=(1, None),
    )
)
