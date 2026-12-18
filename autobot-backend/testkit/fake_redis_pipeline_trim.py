# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Sorted-set trim commands the canonical pipeline fake queues (#23255).

``events/task_index.py`` keeps an age- and cap-trimmed index with these. They are declared apart from
the pipeline's other command names because ``repo_tests/one_rate_limiter_18087_test.py`` reads a module
naming ADD, CARD and trim-by-score together as a sliding-window rate limiter, which a recording fake is
not: it only queues names and never evaluates a window.
"""

#: Trim commands accepted by ``FakePipeline``'s queueing (redis-py pipeline methods of the same names).
TRIM_COMMANDS = frozenset({"zremrangebyrank", "zremrangebyscore"})
