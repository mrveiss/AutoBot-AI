# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_* variables read by the test suites and repository guards (#15719)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ANTHROPIC_API_KEY",
        type=str,
        default="",
        description="Anthropic key the LLM judge fixture uses.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OPENAI_API_KEY",
        type=str,
        default="",
        description="OpenAI key the LLM judge fixture uses.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_JUDGE_TESTS",
        type=bool,
        default=False,
        description="Set to 1 to run the tests that ask a live model to judge output.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LLM_JUDGE_MIN_SCORE",
        type=float,
        default=0.7,
        description="Lowest judge score a test accepts.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MIGRATION_TEST_ADMIN_URL",
        type=str,
        default="",
        description="Admin URL of a disposable Postgres server for the migration tests. Unset: they are skipped.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MIGRATION_TEST_REQUIRE_DB",
        type=bool,
        default=False,
        description="Fail instead of skip when the migration tests have no server (#20080).",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REDIS_STACK_TEST_ENDPOINT",
        type=str,
        default="",
        description="host:port of a disposable Redis Stack for the memory graph tests. Unset: they are skipped.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CODEEXEC_DOCKER_SMOKE",
        type=bool,
        default=False,
        description="Set to 1 to run the code execution smoke test against a Docker daemon.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BGTASK_LEAK_BASELINE",
        type=str,
        default=None,
        description="Baseline file of the background task leak guard. Unset: the file beside the guard.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SYSMODULES_GUARD",
        type=str,
        default="",
        description="Set to off to disable the sys.modules leak guard locally.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SYSMODULES_BASELINE",
        type=str,
        default=None,
        description="Baseline file of the sys.modules leak guard. Unset: the file beside the guard.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_IMPORT_HERMETICITY_SWEEP",
        type=bool,
        default=False,
        description="Set to 1 to run the import hermeticity sweep.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_IMPORT_HERMETICITY_MODULES",
        type=str,
        default="",
        description="Files the import hermeticity sweep is limited to. Blank: all.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PROMTOOL",
        type=str,
        default="/opt/prometheus/promtool",
        description="promtool binary for the alert rule tests, used when none is on PATH.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REQUIRE_PROMTOOL",
        type=bool,
        default=False,
        description="Fail instead of skip when the alert rule tests find no promtool.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PROMTOOL_SELFTEST_CHILD",
        type=bool,
        default=False,
        description="Set by the promtool self-test in its child run, so the child does not start another.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_NIGHTLY",
        type=bool,
        default=False,
        description="Set to true by the nightly run on main; ratchets then compare with the parent commit.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_RATCHET_BASE_SHA",
        type=str,
        default="",
        description="Commit the ratchets compare with. Blank: found from git.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_RATCHET_BASE_REF",
        type=str,
        default="origin/main",
        description="Ref whose merge base the ratchets compare with.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REACH_AUDIT",
        type=bool,
        default=False,
        description="Set to 1 to run the reach floor audit.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REACH_BASE_CACHE_DIR",
        type=str,
        default=None,
        description="Cache directory of the reach base trees. Unset: a per-user one in the temporary directory.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_REACH_BASE_TTL_S",
        type=int,
        default=6 * 3600,
        description="Age in seconds after which a cached reach base tree is stale.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MACHINE_SLOTS",
        type=int,
        default=2,
        description="How many heavy test runs one machine allows at once.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MACHINE_SLOT_BIG_RUN",
        type=int,
        default=100,
        description="Test count from which a run needs a machine slot.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MACHINE_SLOT_DIR",
        type=str,
        default=None,
        description="Directory of the machine slot lock files. Unset: a per-user runtime directory.",
        component="testing",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MACHINE_SLOT_POLL",
        type=float,
        default=5.0,
        description="Seconds between two tries for a machine slot.",
        component="testing",
    )
)
