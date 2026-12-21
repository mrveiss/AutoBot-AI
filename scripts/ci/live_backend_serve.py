#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Run the real backend against the job's own Postgres and Redis for the live-backend tests (#22997).

Reuses the Company OS end-to-end bring-up (``tests/company_os_e2e/_stack.py``): a throwaway database, the production
migrations, one seeded login user, and ``create_app()`` as a subprocess with only the LLM adapter stubbed and every
other service pointed at a closed port. The endpoints come from the ``AUTOBOT_COMPANY_OS_E2E_*`` variables, as there.

Usage: live_backend_serve.py URL_FILE
Writes the base URL to URL_FILE once the backend is healthy, then waits for SIGTERM or SIGINT and tears everything
down. Run with ``PYTHONPATH`` holding the repository root and ``autobot-backend``.
"""

from __future__ import annotations

import signal
import sys
import tempfile
import threading
from pathlib import Path

from tests.company_os_e2e import _stack


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("usage: live_backend_serve.py URL_FILE\n")
        return 2
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    with tempfile.TemporaryDirectory(prefix="live-backend-") as workdir:
        stack = _stack.start(_stack.Endpoints.from_env(), Path(workdir))
        try:
            Path(argv[1]).write_text(stack.base_url, encoding="utf-8")
            stop.wait()
        finally:
            _stack.stop(stack)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
