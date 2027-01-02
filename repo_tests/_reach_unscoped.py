# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The reach declarations that name no scope, and why that set only shrinks (#17914).

Split out of `_reach_policy.py`, which `ALLOWANCE_VERDICTS` keeps at the 600-line cap: every
new allowance-carrying declaration adds an entry there, so the two lists no longer share a file.
"""

from __future__ import annotations

#: Declarations whose `what=` names no scope, because their discovery does not return paths a
#: prefix can describe, or because the population genuinely is the whole tree (`_reach_scope`'s
#: docstring states why `roots=` is opt-in). Compared as a SET in both directions, so a
#: declaration that gains `roots=` must be removed here and a new declaration has to make the
#: decision rather than inherit silence. SHRINKS ONLY.
#:
#: An earlier version of this was a `len(...) <= MAX_UNSCOPED` ceiling whose own comment claimed
#: a set comparison. A comment claiming a stronger check than the code performs is worse than no
#: comment, and a reviewer caught it; the names are frozen here instead.
UNSCOPED = frozenset(
    {
        # #22192: every tracked .py file, since an undocumented _load_module copy could be written in any
        # component; the population is the whole tree by suffix, not a set of prefixes.
        "load-module-one-home-22192",
        # #24221: every tracked .py file, since an undefined network name can be read in any component;
        # the population is the whole tree by suffix, not a set of prefixes.
        "network-constant-reads",
        # #22825: every tracked .py file, since an inline bytes decode could be copied into any component;
        # the population is the whole tree by suffix, not a set of prefixes.
        "decode-redis-value-one-home",
        # #23851: every tracked script and source file, since a redis-cli command can be written in any component;
        # the population is the whole tree by suffix, not a set of prefixes.
        "redis-cli-names-its-port-23851",
        # #23400: every tracked non-test .py file, since a bare SQLite connect could be written in any
        # component; the population is the whole tree, so no prefix describes it.
        "sqlite-pragmas-one-home-23400",
        # #23553: every tracked .py file, since a private own-scope walker can be written in any component.
        "own-scope-walker-one-home-23553",
        "ansible-apt-repo-budget-override-sweep",
        # #17419: the population is the AUTOBOT_* alias NAMES the census extracts, not paths, so no prefix
        # describes it; its file reach is the scoped "env-alias-registry-gap" declaration in the same guard.
        "env-alias-census",
        # #21943: the population is the 4xx status CALLS the detector recognises ("path:line"), not paths, so
        # no prefix describes it; its file reach is the scoped "client-error-detail-sweep-21943" in the same guard.
        "client-error-4xx-calls-21943",
        # #19807: every tracked non-test .py file, since the canned command output could be written in
        # any component; the population is the whole tree, so no prefix describes it.
        "no-simulated-command-output-19807-scan",
        # #19982: every tracked non-changelog file, since the product name can be misspelled into an
        # edition in any component; the population is the whole tree, so no prefix describes it.
        "autobot-has-no-pro-name",
        # #21526: every tracked .py and .md file outside changelogs and archives, since a removed alias name
        # can be written in any component; the population is the whole tree by suffix, not a set of prefixes.
        "unified-config-aliases-gone",
        # #21048: every tracked file, since an automatic caller of the KB setup script could live in any
        # component; the population is the whole tree, so no prefix describes it.
        "kb-wipe-never-invoked",
        # Whole tree (#18940): every tracked test file, wherever a test lives; the population is
        # the test suite itself, so a roots= list would only go stale as tests move.
        "isolated-git-env",
        # #19317: every tracked code/config/env/shell file outside docs -- the whole tree by suffix,
        # since a re-added default can land in any component; a roots= list would only shrink it.
        "tls-cert-dir-one-home-19317",
        # #19437: docs and deployment files by extension (*.md, *.yml, *.j2, *.sh, *.json, ...) over the
        # whole tree, since a tenancy value can be written in any component -- not a set of prefixes.
        "user-mode-values-sweep-19437",
        # #19076: items are (role, unit) pairs from one registry file, not paths -- no roots= to check.
        "role-registry-installed-units",
        # #21183, #21347: the one item is the record file itself, read and parsed -- no roots= to check.
        "glob-declared-uncovered-entries",
        # #19413: every tracked file, so a ChromaDB heartbeat path written anywhere is seen.
        "chromadb-heartbeat-one-home-sweep",
        # #21571: every tracked non-test file whose suffix has block comments, since an unterminated comment or
        # quote can end a file in any component; the population is the whole tree by suffix, not a set of prefixes.
        "no-unterminated-construct-21571",
        # #20894: every tracked non-test python file, since an in-repo log path can be written in any
        # component; the population is the whole tree by suffix, not a set of prefixes.
        "no-in-repo-log-path-20894",
        # #20892/#20894: every tracked path, since a cache or log file can be committed anywhere.
        "no-tracked-cache-or-log-files-20892",
        # #20894: (task file, template) pairs, not paths: the same template appears once per renderer, so no
        # path prefix describes the population.
        "ansible-log-dir-templates-complete-20894",
        # #19318: every tracked code/config file by suffix (.py, .sh, .yml, .j2, .env*, Dockerfile*),
        # wherever a copy of the SLM admin password default could be written -- no prefix describes it.
        "slm-admin-password-one-home-sweep",
        # #19319: every tracked file repo-wide (minus vendored/build parts), wherever a copy of the
        # AUTOBOT_FEATURE_ROUTERS_STRICT default could be written -- no prefix describes it.
        "feature-routers-strict-one-home-19319",
        # #19310: every tracked text file in the repository, so a runtime-dir literal written
        # anywhere is seen; no roots= list could name "wherever someone writes it".
        "system-knowledge-runtime-literal-scan",
        # #19523: items are (ecosystem, directory) pairs from every tracked file name, at any
        # depth -- a new package root can appear anywhere, so no roots= list could name it.
        "dependabot-package-roots",
        # #14789: every tracked package.json at any depth -- an override can appear in a new manifest anywhere.
        "npm-override-manifests",
        "ansible-inventory-shell-sweep",
        # #22247: every tracked shell script by suffix and shebang, so no prefix describes it.
        "shell-scripts-under-pipefail",
        # #21343: items are variable names and (variable, variable) pairs parsed from YAML, not paths.
        "inventory-variable-cycle-variables-21343",
        # #17586: items are (runtime, importer, imported) module-level import edges, not paths.
        "import-cycle-edges",
        "inventory-variable-cycle-references-21343",
        "audio-extension-allowlist",
        "blanket-skip-test-module-sweep",
        # #19324: an extension filter (*.py, *.sh, *.yml, .env*, ...) over the whole tree, not a set of prefixes.
        "browser-port-single-home-scan",
        # #22391: extension globs over four source trees (py, ts, vue), not a set of prefixes.
        "ssh-default-port-single-home-scan",
        # #19544: every tracked .py in the repository, wherever a second path->ceiling table could be written.
        "ceiling-table-sweep-19544",
        # #19279: requirements files live in every package directory; a glob, not a set of prefixes.
        "landing-page-declared-dependencies",
        # #21071: every tracked non-test .py, wherever a hand-rolled log-once flag could be written; no prefix
        # describes it.
        "log-once-hand-rolled-sweep-21071",
        # #24624: every tracked non-test .py, wherever a subscriber could wait on its own; no prefix describes it.
        "one-subscription-wait-sweep",
        "chromadb-bind-host-override-candidates",
        "chromadb-bind-launch-sites",
        "chromadb-compose-port-sites",
        "chromadb-compose-services",
        # #14908: items are export names parsed from the kit index, not paths.
        "kit-export-names-14908",
        # #19321/#19322: every tracked file outside docs and tests, wherever a copy could be
        # re-added; a roots= list would name the whole tree and go stale as it grows.
        "chromadb-port-one-home-scan",
        "slm-node-id-one-home-scan",
        "collectable-modules-inert-on-import",
        "component-style-block-sweep",
        "compose-files",
        "config-router-auth-coverage",
        "conflict-marker-scanned-files",
        "connector-redaction-sweep",
        # #19315: items are (path, line, var, value) assignments across the whole tree, not paths.
        "deployment-profile-writers-19315",
        "detect-environment-env-files",
        "docstring-restatement-scan",
        "dpkg-ansible-registrations",
        "dpkg-list-call-sites",
        "enum-hand-copy-census",
        "env-var-bare-cast",
        "excluded-tree-size-debt",
        "fastapi-validation-handler",
        "git-repo-root-call-site-files",
        "hardcoded-colour-scan",
        "hooks-path-override",
        "import-hermeticity",
        "important-declaration-sweep",
        "kb-content-redaction-chokepoint",
        "nginx-play-level-yml-sweep",
        "no-created-by-admin-literal",
        "nosec-b615-suppression-sweep",
        "npm-audit-workspace-coverage",
        "post-sync-branch-functions",
        "prompt-injection-detector-strict-mode",
        "redaction-concept-census",
        "redis-config-path-census",
        # Whole tree (#18999): walks the repo root and excludes by rule, so a new top-level
        # directory is swept with no edit; a roots= list would turn that into a red.
        "redis-keys-runtime-18999-scan",
        "reduced-motion-animate-call",
        "reduced-motion-animate-option",
        "reduced-motion-apex-animations",
        "reduced-motion-smooth-scroll",
        "response-model-secret-scan",
        "router-auth-coverage",
        "slm-agent-single-definition-19040",  # every tracked .py/.yml/.yaml/.j2: no prefix describes it (#19040)
        "slm-frontend-components",
        "slm-frontend-locale-keys",
        "slm-scripts-importing-services",
        "sqlalchemy-requirements-files",
        "tracked-key-material",
        "tts-address-env-name-sweep",
        "undefined-css-var-scan",
        "vnc-password-not-in-frontend-source",
        "websocket-subprotocol-echo",
        "workflow-job-parse-sweep",
        "workflow-rc-capture",
        # #21527: every tracked .py file, since a blocking sleep in a coroutine can be written in any
        # component; the population is the whole tree by suffix, so no prefix describes it.
        "no-sleep-in-async-21527",
        "worker-identity-one-home-21518",  # every tracked non-test .py: an identity can live anywhere (#21518)
        # #21713: the items are parsed workflow jobs, not paths, so no prefix describes them.
        "release-promotion-base-wiring-21713",
        # #22110: every tracked non-test .py file, since a second with_error_handling can be defined in any
        # component; the population is the whole tree by suffix, not a set of prefixes.
        "with-error-handling-tracked-sources",
        # #23426: the items are probe registration call sites ("path:line"), not paths, so no prefix describes them.
        "probe-singleton-peek-only-23426",
        # #23426: the items are collection .get call sites ("path:line"), not paths, so no prefix describes them.
        "chroma-get-bounded-23426",
        # #23643: tracked files matching the full-suite globs, several of which match by name at any depth
        # (requirements, pyproject), so no path prefix describes them.
        "full-suite-trigger-paths-23643",
        # #17450: every tracked product .py file, since a store can be written in any component; the population is
        # the whole tree by suffix and test-file rule, so no prefix describes it.
        "persisted-concepts-17450",
        # #23632: every tracked file, since a key-shaped literal can be written in any file of any component.
        "no-keyshaped-literals",
        # #14982: every tracked conftest.py and testkit file, since a stub module can be added beside any test
        # tree; the population is chosen by file name at any depth, not by a set of prefixes.
        "conftest-testkit-stubs-14982",
    }
)
