# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The code-intelligence route modules are tested against the real analyzers (#13181)."""

from api import analytics_precommit


def test_the_check_catalogue_is_the_engines() -> None:
    """A stand-in engine left this catalogue empty."""
    from code_intelligence.precommit_analyzer import BUILTIN_CHECKS

    assert "SEC001" in analytics_precommit.BUILTIN_CHECKS
    assert set(analytics_precommit.BUILTIN_CHECKS) == set(BUILTIN_CHECKS)


def test_the_route_module_binds_the_real_redis_optimizer() -> None:
    import api.code_intelligence as routes

    assert routes.RedisOptimizer.__module__ == "code_intelligence.redis_optimizer"
