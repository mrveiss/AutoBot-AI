# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Env vars for the tool-execution time budgets (autobot_shared/tool_timeouts.py, #19729).

A sibling of ``env_registry_agent_runtime.py``, which sat too close to the file-size ceiling
to take them; it imports this module. It also holds the chat-graph and ask-human vars
(autobot_shared/ssot_chat_graph_settings.py, #21024); ``AUTOBOT_ASK_HUMAN_TIMEOUT_SECONDS`` stays
registered in ``env_registry_agent_runtime.py`` (one registration). The third-party reader / search vars
(autobot_shared/ssot_web_research.py, #21850) are registered at the end, with their URL defaults.
"""

from __future__ import annotations

from autobot_shared import env_registry_approvals  # noqa: F401  (registers the approval gate's vars, #18412)
from autobot_shared import env_registry_verifier  # noqa: F401  (registers the pre-action verifier's vars, #21844)
from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TOOL_CALL_TIMEOUT_MS",
        type=int,
        default=30000,
        range=(1, None),
        description=(
            "Milliseconds one tool call may run before it is timed out, for both the agent "
            "loop and the parallel tool executor (autobot_shared/tool_timeouts.py, #19729). "
            "Raising it lets slow tools finish; lowering it fails a hung tool sooner. Minimum 1."
        ),
        component="agent_loop",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TOOL_GROUP_TIMEOUT_MS",
        type=int,
        default=60000,
        range=(1, None),
        description=(
            "Milliseconds one group of tool calls (one agent-loop iteration) may run, for both "
            "the agent loop and the parallel tool executor (autobot_shared/tool_timeouts.py, "
            "#19729, #19900). Never below the per-call budget: a smaller value is raised to "
            "AUTOBOT_TOOL_CALL_TIMEOUT_MS where it is read. Minimum 1."
        ),
        component="agent_loop",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AGENT_LOOP_TOTAL_TASK_TIMEOUT_MS",
        type=int,
        default=600000,
        range=(1, None),
        description=(
            "Milliseconds one whole agent-loop task may run before it is cancelled and fails with "
            "a timeout (autobot_shared/tool_timeouts.py, agent_loop/timeouts.py, #17469). Default "
            "600000 (10 minutes). The chat-graph turn keeps its own budget, "
            "AUTOBOT_CHAT_TURN_TIMEOUT_SECONDS. Minimum 1."
        ),
        component="agent_loop",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ASK_HUMAN_ESCALATION_POLICY",
        type=str,
        default="abandon",
        description=(
            "What the agent loop does when an ask-human question times out: "
            "abandon, default or re_ask (#21024); any other value fails config load. Defined once in SSOT "
            "(config.llm.ask_human_escalation_policy)."
        ),
        component="agent_loop",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_PLANNER_ENABLED",
        type=bool,
        default=False,
        description=(
            "Enables the planner node in the chat graph, the canonical loop "
            "(#21023, #20846). Off by default; enabling adds planning to chat turns."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_PLANNER_TIMEOUT_SECONDS",
        type=int,
        default=30,
        description=(
            "Seconds the chat planner may take to write a plan (#21023); past it the turn runs " "without a plan."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_PLANNER_MIN_MESSAGE_CHARS",
        type=int,
        default=24,
        description=(
            "Chat turns shorter than this many characters skip the planner, which otherwise adds one "
            "LLM call (bounded by AUTOBOT_CHAT_PLANNER_TIMEOUT_SECONDS) before the first token (#21023)."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_STALL_ESCALATION",
        type=str,
        default="stop",
        description=(
            "What the chat graph does when a turn stalls: stop halts the turn, "
            "ask escalates to the human (#21022, #20846); any other value fails config load."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_STALL_ANSWER_MAX_CHARS",
        type=int,
        default=2000,
        description=(
            "Longest answer to a chat stall question that is passed to the model; longer text is truncated " "(#21022)."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PLAN_TTL_SECONDS",
        type=int,
        default=86400,
        description=(
            "Seconds a stored plan (Redis key autobot:plans:<session>:<id>) is kept before it expires "
            "(#21023). Default 24 hours."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_NAVIGATE_EXCERPT_MAX_CHARS",
        type=int,
        default=1500,
        description=(
            "Cap on the visible-text excerpt a navigate result carries after the URL and "
            "title; whitespace runs are collapsed first (#21772). The browser worker reads the same variable, so the "
            "worker and the backend share one cap."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WEB_SEARCH_MAX_RESULTS",
        type=int,
        default=5,
        description="How many results web_search returns when the model sets no max_pages (#23512).",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_WEB_SEARCH_RESULTS_MAX_CHARS",
        type=int,
        default=3000,
        description=(
            "Cap on the content of one web_search result block handed to the model and shown in the chat "
            "(#23512). Whitespace runs are collapsed first, so the cap counts content, not layout padding."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_SEARCH_SNIPPET_MAX_CHARS",
        type=int,
        default=500,
        description=(
            "Cap on the snippet a web_search result carries from the browser worker's search-engine scrape; "
            "whitespace runs are collapsed first (#21877). Read by the browser worker only."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_NAVIGATE_EXCERPT_TIMEOUT_MS",
        type=int,
        default=2000,
        description=(
            "Deadline in milliseconds for reading the navigate excerpt (#21772); on expiry the excerpt is empty and "
            "the navigation result is kept. Read by the browser worker."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_GUARD_PYTHON",
        type=str,
        default="",
        description=(
            "Python that runs the browser worker's egress proxy (#16562); empty means the worker's own venv. "
            "Read by the browser worker."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_GUARD_PUBLIC_PORT",
        type=int,
        default=0,
        description=(
            "Loopback port of an externally run public egress proxy (compose sidecar, #16562); when both guard "
            "ports are set the browser worker starts no proxy of its own."
        ),
        component="backend",
        range=(0, 65535),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_GUARD_INTERNAL_PORT",
        type=int,
        default=0,
        description=(
            "Loopback port of an externally run internal egress proxy (compose sidecar, #16562); when both guard "
            "ports are set the browser worker starts no proxy of its own."
        ),
        component="backend",
        range=(0, 65535),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_PARSE_RETRY_BUDGET",
        type=int,
        default=2,
        description=(
            "DEPRECATED, read for one release: the old name of AUTOBOT_CHAT_INVALID_CALL_LIMIT (#21843). Used "
            "only as that variable's default when it is unset; set AUTOBOT_CHAT_INVALID_CALL_LIMIT instead."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TOOL_TIMING_MAX_AGE_SECONDS",
        type=float,
        default=3600.0,
        description=(
            "Seconds after which a tool call's recorded start is discarded if its after-hook never fired, so a "
            "missed hook leaves no stale entry (#21879)."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_RLM_EVAL_TIMEOUT_MS",
        type=int,
        default=10000,
        description=(
            "Milliseconds the RLM response-quality evaluator's LLM call may take (#21845). On expiry the "
            "verdict is INDETERMINATE with no score, never a passing one."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_INVALID_CALL_LIMIT",
        type=int,
        default=2,
        description=(
            "Invalid tool calls one chat turn tolerates (#20848, #21843): the times it tells the model its "
            "TOOL_CALL did not parse and asks again, on the graph path and the legacy loop alike; past it the "
            "user gets the readable no-answer fallback, never the raw markup. Replaces "
            "AUTOBOT_CHAT_PARSE_RETRY_BUDGET, which is still read as the default for one release."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_THREAT_AGENT_ACTION_RATE_LIMIT_PER_MINUTE",
        type=int,
        default=120,
        description=(
            "Agent tool calls per minute for one verified user before threat detection flags a volume anomaly "
            "(#18844); overridden by thresholds.agent_action_rate_limit_per_minute in the threat-detection config."
        ),
        component="security",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_IMAGE_PERSIST_MAX_CHARS",
        type=int,
        default=1_500_000,
        description=(
            "Largest browser screenshot data URL (characters) stored on a chat message (#21847). The session "
            "document is read whole on every turn, so a larger image is shown this turn but not persisted."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_PROOF_SCAN_MAX_CHARS",
        type=int,
        default=200000,
        description=(
            "Most characters of one tool step's output (or of an answer) that the answer-proof check reads for "
            "quotable values (#21976). More is read up to this size and the proof is marked partial."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_VM_REQUEST_TIMEOUT_S",
        type=float,
        default=60.0,
        description=(
            "Seconds the browser automation MCP bridge waits for one Browser VM action before it answers with a "
            "timeout (#18056). Must be a positive finite number; anything else falls back to the default."
        ),
        component="agent_tools",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BROWSER_VM_HEALTH_TIMEOUT_S",
        type=float,
        default=5.0,
        description=(
            "Seconds the browser MCP status route waits for the Browser VM health probe before it reports the VM "
            "unavailable. Must be a positive finite number; anything else falls back to the default."
        ),
        component="agent_tools",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MCP_BROWSER_RATE_WINDOW_S",
        type=int,
        default=60,
        range=(1, 86400),
        description=(
            "Length in seconds of the sliding window that AUTOBOT_MCP_BROWSER_RATE_LIMIT counts requests over "
            "(#18087). Out-of-range values fall back to the default."
        ),
        component="agent_tools",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_INVALID_TOOL_ABORT_LIMIT",
        type=int,
        default=4,
        description=(
            "Consecutive unknown-tool calls after which a chat turn stops with an honest failure and an audit "
            "entry instead of repeating the tools reminder (#20848). Must exceed AUTOBOT_CHAT_INVALID_CALL_LIMIT, "
            "where the reminder starts."
        ),
        component="chat_workflow",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_CONTINUATION_FULL_STEPS",
        type=int,
        default=3,
        description=(
            "Newest tool steps a chat continuation prompt renders in full (#16621); older steps are collapsed to a "
            "digest and an anchor read back with read_spilled_output."
        ),
        component="chat_workflow",
        range=(1, 50),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_COLLAPSED_STEP_END_CHARS",
        type=int,
        default=300,
        description=("Characters of a collapsed continuation step's output kept at each end, head and tail (#16621)."),
        component="chat_workflow",
        range=(1, 5000),
    )
)

#: One home for the two destinations: ``ssot_web_research.py`` reads them back from here, so the
#: registry, the SSOT field defaults and the generated docs table cannot drift apart.
THIRD_PARTY_URL_DEFAULTS = {
    "AUTOBOT_THIRD_PARTY_READER_BASE_URL": "https://r.jina.ai/",
    "AUTOBOT_THIRD_PARTY_SEARCH_BASE_URL": "https://s.jina.ai/",
}

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_THIRD_PARTY_FAST_PATHS_ENABLED",
        type=bool,
        default=False,
        description=(
            "Default for the admin opt-in that lets web fetch, link ingestion and content reach send URLs and "
            "search queries to a third-party reader or search service (#21850). Off by default: nothing leaves "
            "unasked. The saved web research setting overrides it (config.feature.third_party_fast_paths_enabled)."
        ),
        component="web_research",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_THIRD_PARTY_READER_BASE_URL",
        type=str,
        default=THIRD_PARTY_URL_DEFAULTS["AUTOBOT_THIRD_PARTY_READER_BASE_URL"],
        description=(
            "Base URL of the third-party reader service: GET <base><page url> returns the page as markdown. "
            "Used only when the third-party fast paths are enabled "
            "(config.feature.third_party_reader_base_url, #21850)."
        ),
        component="web_research",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_THIRD_PARTY_SEARCH_BASE_URL",
        type=str,
        default=THIRD_PARTY_URL_DEFAULTS["AUTOBOT_THIRD_PARTY_SEARCH_BASE_URL"],
        description=(
            "Base URL of the third-party search service: GET <base><url-encoded query> returns search results. "
            "Used only when the third-party fast paths are enabled "
            "(config.feature.third_party_search_base_url, #21850)."
        ),
        component="web_research",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MINIFIED_MIN_LENGTH",
        type=int,
        default=200,
        range=(1, None),
        description=(
            "Characters a single line must exceed before the auto-tools sanitizers consider its context minified "
            "third-party code (#19046). Beyond the length, the line must also hold more than "
            "AUTOBOT_MINIFIED_MIN_COMMAS commas OR contain a dotted identifier chain such as a.b.c; then the "
            "match is skipped. A malformed value falls back to the default; minimum 1."
        ),
        component="analytics",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MINIFIED_MIN_COMMAS",
        type=int,
        default=10,
        range=(0, None),
        description=(
            "Commas a line longer than AUTOBOT_MINIFIED_MIN_LENGTH must exceed to count as minified (#19046). "
            "Alternatively that long line counts as minified when it contains a dotted identifier chain such as "
            "a.b.c, regardless of its commas. A malformed value falls back to the default; minimum 0."
        ),
        component="analytics",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MINIFIED_MAX_WHITESPACE_RATIO",
        type=float,
        default=0.1,
        range=(0.0, 1.0),
        description=(
            "Fraction of whitespace above which a long context is hand-written, not minified, so the auto-tools "
            "sanitizers still scan it (#19046). A malformed value falls back to the default; clamped to 0..1."
        ),
        component="analytics",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CAPTCHA_AGENT_SOLVE_TIMEOUT_SECONDS",
        type=float,
        default=20.0,
        range=(1.0, None),
        description=(
            "Seconds the research browser spends on its agent-side CAPTCHA solve attempt before it gives up "
            "and registers the CAPTCHA as a pending user request (#23522). Raising it gives the local solver "
            "more time but holds the browse request longer; minimum 1."
        ),
        component="agent_tools",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CAPTCHA_VERIFY_ATTEMPTS",
        type=int,
        default=3,
        range=(1, None),
        description=(
            "How many times the research browser re-checks the page for a CAPTCHA widget after submitting an "
            "agent-side answer, before it treats the solve as failed and escalates to the user (#23522). Minimum 1."
        ),
        component="agent_tools",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CAPTCHA_VERIFY_DELAY_SECONDS",
        type=float,
        default=1.0,
        range=(0.0, None),
        description=(
            "Seconds the research browser waits before each re-check of the page after submitting an "
            "agent-side CAPTCHA answer (#23522). Total verify time is this times AUTOBOT_CAPTCHA_VERIFY_ATTEMPTS."
        ),
        component="agent_tools",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ROBOTS_MAX_BYTES",
        type=int,
        default=500 * 1024,
        range=(500 * 1024, None),
        description=(
            "Bytes of a site's robots.txt that are parsed, for web fetch and content reach "
            "(autobot_shared/robots_text.py, #24260). The rest of a longer file is ignored. "
            "Minimum 512000, the 500 KiB that RFC 9309 asks for."
        ),
        component="web_research",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SITEMAP_MAX_BYTES",
        type=int,
        default=50 * 1024 * 1024,
        range=(1024, None),
        description=(
            "Largest sitemap the site mapper reads (web_fetch/site_mapper.py, #24260); a longer one is skipped, "
            "since cut XML cannot be parsed. The default is the sitemap protocol's 50 MB. Minimum 1024."
        ),
        component="web_research",
    )
)
