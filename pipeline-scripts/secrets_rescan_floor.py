#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fail a detect-secrets rescan that read less than the committed baseline holds (#16275).

The ``secret-detection`` job in ``security.yml`` rescans every tracked file and
fails on any finding the committed ``.secrets.baseline`` does not hold as
audited. That comparison is one-sided. A rescan that reads NOTHING -- a filter
in the baseline's own settings widened to match every file, a plugin set that
matches nothing, an empty file list -- yields no findings, so no finding is new,
and the step would pass. That is #16275's own failure mode, a scanner reporting
clean on what it never read, one layer further in.

So the rescan's count is asserted, not only printed:

* it must not be zero while the committed baseline holds findings;
* it must not fall below :data:`FLOOR`;
* the committed baseline must not fall below :data:`FLOOR` either, so removing
  audited entries is a deliberate line in a diff that lowers the floor.

Only counts are printed -- never a path, a hash or a value.

Usage::

    python3 pipeline-scripts/secrets_rescan_floor.py \\
        --rescanned .secrets.baseline --committed COMMITTED_COPY.json

Exit 0 when the rescan read enough, 1 when it did not. An unreadable or
malformed baseline raises, so it can never read as zero.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

#: Measured 2026-09-20 (#17134): the committed baseline holds 1,414 findings,
#: up from the 1,331 measured 2026-09-11 as the security train's audited entries
#: accumulated. The floor sits 31 below, the same margin as that first pinning,
#: so a rescan that loses more than that is a narrowed scan, not a cleaner tree.
#: Lower it only in the change that removes baseline entries; raise it as audited
#: entries accumulate. repo_tests/no_tracked_key_material_test.py holds it at or
#: under the committed count and within a fixed headroom of it.
#:
#: 1,885 measured 2026-09-24 against 1,916 committed, same 31 margin. The jump
#: from 1,383 is #14781 bringing the SLM console to eleven locales: ten generated
#: `autobot-slm-frontend/src/locales/*.json` carry ~52 `Secret Keyword` findings
#: each -- UI labels reading "Password", "API Key" and the like, audited
#: `is_secret: false`. That is the same shape already accepted for
#: `autobot-frontend/src/i18n/locales` (632 entries across its own eleven files),
#: so it is the established treatment rather than a new exemption, and 22
#: `Private Key` entries come OUT in the same change.
#:
#: 1,369 measured 2026-09-25 against 1,400 committed, same 31 margin. DOWN from
#: 1,885 because #14781's ten GENERATED SLM locale files left the scan: they are
#: produced by `scripts/lift_locale_translations.py` from sources that are
#: themselves scanned, so 505 of their entries were 10x the findings for 0x the
#: coverage. Lowered in the change that removes the entries, as this file's own
#: rule requires.
#:
#: 960 measured 2026-12-06 against 978 committed, an 18 margin. DOWN from 1,369 because
#: #22746 pruned the values identical to English from the ten non-English main-app locale
#: files, and the 409 `Secret Keyword` findings that sat on those copies left the baseline
#: with them. Lowered in the change that removes the entries, as this file's own rule requires.
#:
#: 955 measured 2026-12-20 against 955 committed. DOWN from 956 because #23412 moved the
#: LangSmith key to the vault: the one `Secret Keyword` finding on its test fixture
#: (test_langsmith_observer.py: 1) left the baseline with it.
#:
#: 956 measured 2026-12-20 against 956 committed. DOWN from 960 because #23409 moved the
#: speech-provider credentials to the vault: six `Secret Keyword` findings on literal env-key
#: reads and test fixtures left the baseline with them (google_provider.py: 1,
#: test_cloud_providers.py: 4, test_selection.py: 1). Lowered in the change that removes the
#: entries, as this file's own rule requires.
#:
#: 922 counted 2026-12-23: the committed baseline once both halves of #23632 are merged (this change
#: and #23634), a zero margin. DOWN from 956 because #23632 builds key-shaped test values at run time
#: (autobot_shared/fake_credentials.py) instead of holding them as literals: 41 findings in 21 files left
#: the baseline with them (Base64 High Entropy String: 17, Secret Keyword: 15, AWS Access Key: 4,
#: Private Key: 3, JSON Web Token: 1, GitLab Token: 1). #23634 takes four more off SecretsManager.vue
#: and adds eleven audited `Secret Keyword` entries on the locale placeholder strings that replace them.
#: Lowered in the change that removes the entries, as this file's own rule requires.
#:
#: 921 counted 2026-12-24 against 921 committed, on the merge of main into #23632. DOWN from 922
#: because the LangSmith test fixture finding that the 955 entry above records as removed by #23412
#: (on main) was still in the 922 count. No other entry moved.
#:
#: 920 counted 2026-12-24 against 920 committed, after main's #23719 came into #23632 (merge 68b102e0f4).
#: DOWN from 921 because #23719 removed the `autobot-backend/conftest.py` `Secret Keyword` entry together
#: with the conftest Redis stand-in that it replaced (#22324). No other entry moved.
#:
#: 919 counted 2026-12-25 against 919 committed. DOWN from 920 because #23809 rewrote the example in
#: docs/security/WEBHOOK_AUTHENTICATION.md that held a `Secret Keyword` finding. No other entry moved.
#:
#: 918 counted 2026-12-26 against 918 committed. DOWN from 919 because #23926 changed the test in
#: test_backend_db_credential_source_12883.py that held a `Base64 High Entropy String` finding. No other
#: entry moved.
#:
#: 917 counted 2026-12-28 against 917 committed. DOWN from 918 because #14042 changed the line in
#: autobot-backend/services/provider_key_vault.py that held a `Secret Keyword` finding. No other entry moved.
#: 916 counted 2026-12-28 against 916 committed. DOWN from 917 because #24065 moved the kind of secret that
#: autobot-backend/llm_shared/provider_auth.py spelled out into an enum, which the keyword detector passes over.
#:
#: 915 counted 2027-01-02 against 915 committed. DOWN from 916 because #18560 removed the test module
#: test_modern_ai_integration_anthropic_sampling.py together with the client it tested, and its one
#: `Secret Keyword` finding with it. No other entry moved.
FLOOR = 915


def count_findings(baseline: object) -> int:
    """Findings in a parsed detect-secrets baseline. Anything malformed raises."""
    results = baseline.get("results") if isinstance(baseline, dict) else None
    if not isinstance(results, dict):
        raise ValueError("not a detect-secrets baseline: no 'results' mapping")
    if not all(isinstance(entries, list) for entries in results.values()):
        raise ValueError("not a detect-secrets baseline: a 'results' entry is not a list")
    return sum(len(entries) for entries in results.values())


def floor_problems(rescanned: int, committed: int, floor: int = FLOOR) -> list[str]:
    """Every way the rescan read too little. An empty list means it read enough."""
    problems = []
    if rescanned == 0 and committed > 0:
        problems.append(
            f"the rescan read 0 findings while the committed baseline holds {committed}"
            " -- a scan that read nothing, not a clean tree"
        )
    if rescanned < floor:
        problems.append(
            f"the rescan read {rescanned} findings, below the floor of {floor}"
            " -- a narrowed scan, not a cleaner tree"
        )
    if committed < floor:
        problems.append(
            f"the committed baseline holds {committed} findings, below the floor of {floor}"
            " -- lower FLOOR in the change that removes entries"
        )
    return problems


def _load(path: Path) -> object:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail a detect-secrets rescan that read too little.")
    parser.add_argument("--rescanned", type=Path, required=True, help="the baseline the rescan rewrote")
    parser.add_argument("--committed", type=Path, required=True, help="a copy of the committed baseline")
    args = parser.parse_args(argv)
    rescanned = count_findings(_load(args.rescanned))
    committed = count_findings(_load(args.committed))
    summary = f"detect-secrets rescan read {rescanned} finding(s); committed baseline holds {committed}; floor {FLOOR}"
    print(summary)  # noqa: print
    problems = floor_problems(rescanned, committed)
    for problem in problems:
        print(f"::error::{problem}")  # noqa: print
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
