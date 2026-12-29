# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Guards that still call ``ast.parse`` directly (#20814).

Read by ``parse_cache_test.py``, which fails on a direct caller missing from
this set AND on an entry whose file no longer calls ``ast.parse``. Shrink only:
remove a path in the change that moves its file to ``tools.lint._parse_cache``.

Empty since #20820 split the last four. Keep it empty.
"""

ALLOWED_DIRECT: frozenset[str] = frozenset()
