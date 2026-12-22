#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Test real AutoBot startup time without importing heavy libraries
"""

import functools
import os
import sys
import time

# #14518: the first-party imports below carried a stale ``backend.`` package
# prefix -- no ``backend`` package exists -- and autobot-backend was never on
# sys.path, so this script raised ModuleNotFoundError on its own import block
# before doing any work. Add the directory the way the other operator entry
# points in this tree do (#14129).
import repo_root_bootstrap  # noqa: E402,F401 - puts the repo root on sys.path (#22566)

repo_root_bootstrap.add_backend_to_path()

from autobot_shared.api_routing.router_routes import effective_route_count  # noqa: E402


def _leaves_main_as_found(test):
    """Put ``sys.modules['main']`` back as the test found it (or absent): the backend ``main`` it imports is
    this test's, and must not stay installed for whatever runs next (the sys.modules leak guard)."""

    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        had, prior = "main" in sys.modules, sys.modules.get("main")
        try:
            return test(*args, **kwargs)
        finally:
            if had:
                sys.modules["main"] = prior
            else:
                sys.modules.pop("main", None)

    return wrapper


def _backend_main():
    """Import ``autobot-backend/main.py``, not the deprecated repo-root ``main.py`` shim.

    Both are the top-level name ``main``, and the repo root sits ahead of ``autobot-backend`` on
    ``sys.path`` under pytest (``add_backend_to_path`` keeps an existing entry where it is), so a bare
    ``import main`` got the shim, which has no ``app``. Backend goes first for the import only.
    """
    backend = os.fspath(repo_root_bootstrap.REPO_ROOT / "autobot-backend")
    cached = sys.modules.get("main")
    if cached is not None and os.path.dirname(getattr(cached, "__file__", "") or "") != backend:
        del sys.modules["main"]
    saved = list(sys.path)
    sys.path.insert(0, backend)
    try:
        import main
    finally:
        sys.path[:] = saved
    return main


@_leaves_main_as_found
def test_backend_import():
    """Test just importing backend without creating app"""
    print("🔍 Testing AutoBot Backend Import Speed")
    print("=" * 50)

    start_time = time.time()

    print("📦 Importing backend main (with lazy loading)...")
    import_start = time.time()
    main = _backend_main()

    import_duration = time.time() - import_start

    print(f"✅ backend main imported in: {import_duration:.3f}s")

    # autobot-backend/main.py builds the app at import (``app = create_app()``), so the import time above
    # already includes the creation; there is no lazy wrapper left to force (``_ensure_app`` is gone).
    print(f"📋 App type: {type(main.app)}")
    print(f"📋 App class: {main.app.__class__.__name__}")

    print("\n🚀 Reading the FastAPI app...")
    app_start = time.time()
    actual_app = main.app
    app_duration = time.time() - app_start
    assert hasattr(actual_app, "routes"), type(actual_app)

    print(f"✅ FastAPI app created in: {app_duration:.3f}s")
    print(f"📋 Actual app type: {type(actual_app)}")

    total_time = time.time() - start_time
    print("\n🎯 SUMMARY:")
    print(f"Import time       : {import_duration:6.3f}s ({import_duration/total_time*100:4.1f}%)")
    print(f"App creation time : {app_duration:6.3f}s ({app_duration/total_time*100:4.1f}%)")
    print(f"Total time        : {total_time:6.3f}s")

    return import_duration, app_duration


@_leaves_main_as_found
def test_uvicorn_startup():
    """Test uvicorn startup simulation"""
    print("\n\n🚀 Testing Uvicorn-style Startup")
    print("=" * 50)

    # Simulate what uvicorn does - it imports the module and accesses app attributes
    start_time = time.time()

    # This is what uvicorn roughly does:
    # 1. Import the module
    main = _backend_main()

    import_time = time.time() - start_time

    # 2. Access app attributes (this should trigger lazy creation)
    access_start = time.time()
    app_type = type(main.app)  # This might trigger app creation
    # Counted through the mount-aware traversal (#15093): `len(main.app.routes)`
    # counts deferred include_router entries, not endpoints, so it under-reports
    # by orders of magnitude on the declared fastapi floor.
    routes = effective_route_count(main.app)  # accessing app.routes is what triggers creation
    access_time = time.time() - access_start

    total_time = time.time() - start_time

    print(f"✅ Module import      : {import_time:6.3f}s")
    print(f"✅ App access/creation: {access_time:6.3f}s")
    print(f"📋 App has {routes} routes ({app_type.__module__}.{app_type.__name__})")
    print(f"🎯 Total uvicorn-style: {total_time:6.3f}s")

    return total_time


if __name__ == "__main__":
    import_dur, app_dur = test_backend_import()
    uvicorn_total = test_uvicorn_startup()

    print("\n🏆 PERFORMANCE ANALYSIS:")
    print(f"Just importing backend: {import_dur:6.3f}s")
    print(f"Full app creation:      {app_dur:6.3f}s")
    print(f"Uvicorn simulation:     {uvicorn_total:6.3f}s")

    if import_dur < 1.0:
        print("✅ Import speed is GOOD (< 1s)")
    elif import_dur < 5.0:
        print("⚠️  Import speed is OK (1-5s)")
    else:
        print("❌ Import speed is SLOW (> 5s)")

    if app_dur < 10.0:
        print("✅ App creation speed is GOOD (< 10s)")
    elif app_dur < 30.0:
        print("⚠️  App creation speed is OK (10-30s)")
    else:
        print("❌ App creation speed is SLOW (> 30s)")
