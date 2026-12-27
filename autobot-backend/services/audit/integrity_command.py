# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audit-chain verification as a command: ``python -m services.audit.integrity_command [--from-seq N]`` (#17219).

It is a module of its own because it starts an event loop. ``services.audit.integrity`` is imported by the
Celery task that verifies the chain on a schedule (#22005), and what a task imports may not start one (#20887).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from services.audit.integrity import report_summary, verify_chain


def main(argv: list[str] | None = None) -> int:
    """Verify the chain and print the report; exit 0 when the chain verifies, 1 when not."""
    parser = argparse.ArgumentParser(
        prog="python -m services.audit.integrity_command", description="Verify the audit_logs hash chain (#17219)"
    )
    parser.add_argument("--from-seq", type=int, default=None, help="verify from this chain_seq (default: the genesis)")
    report = asyncio.run(verify_chain(parser.parse_args(argv).from_seq))
    sys.stdout.write(json.dumps(report_summary(report), indent=2) + "\n")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
