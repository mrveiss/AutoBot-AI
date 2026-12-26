# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18998: worker loops build the LLM service on other threads; racing threads still get one instance."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from testkit.real_llm_service import load_real_llm_service

llm_service = load_real_llm_service()  # conftest stubs ``services.llm_service``


class _Slow:
    built = 0

    def __init__(self) -> None:
        time.sleep(0.05)  # long enough for every thread to pass the unlocked check
        type(self).built += 1


def test_racing_threads_build_one_service(monkeypatch) -> None:
    monkeypatch.setattr(llm_service, "_service_instance", None)
    monkeypatch.setattr(llm_service, "LLMService", _Slow)

    with ThreadPoolExecutor(max_workers=4) as pool:
        services = list(pool.map(lambda _: llm_service.get_llm_service(), range(4)))

    assert _Slow.built == 1 and len(set(map(id, services))) == 1
