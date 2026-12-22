# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The route-order reader follows a mount helper (#23533).

What it cannot read is reported in ``order.unresolved``, never read as empty.
"""

from __future__ import annotations

from pathlib import Path

from repo_tests._route_order import RouteOrder, is_test_path, slm_routes

_ROUTER = (
    "from fastapi import APIRouter\n\n"
    'router = APIRouter(prefix="/{p}")\n\n\n'
    '@router.get("/{{x}}")\n'
    "async def h(x): ...\n"
)


def _tree(root: Path, main: str, **modules: str) -> RouteOrder:
    (root / "main.py").write_text(main, encoding="utf-8")
    for dotted, text in modules.items():
        (root / f"{dotted}.py").write_text(text, encoding="utf-8")
    return RouteOrder(root)


def _paths(order: RouteOrder) -> list[str]:
    return [r.path for r in slm_routes(order)]


def test_a_helper_in_main_s_import_expands_in_place(tmp_path):
    order = _tree(
        tmp_path,
        "from mounts import mount\nfrom ra import router as ra\n\napp.include_router(ra, prefix='/api')\nmount(app)\n",
        mounts=(
            "from ra import router as ra\nfrom rb import router as rb\n\n\n"
            "async def mount(app):\n    app.include_router(rb, prefix='/api')\n"
        ),
        ra=_ROUTER.format(p="a"),
        rb=_ROUTER.format(p="b"),
    )
    assert _paths(order) == ["/api/a/{x}", "/api/b/{x}"] and not order.unresolved


def test_a_helper_in_a_missing_module_is_reported_not_empty(tmp_path):
    order = _tree(tmp_path, "from nowhere import mount\n\nmount(app)\n")
    assert _paths(order) == []
    assert any("mount helper mount unresolved" in line for line in order.unresolved)


def test_a_helper_without_a_def_or_a_parameter_is_reported(tmp_path):
    order = _tree(tmp_path, "from mounts import gone, bare\n\ngone(app)\nbare(app)\n", mounts="def bare():\n    pass\n")
    assert _paths(order) == []
    assert len([line for line in order.unresolved if "mount helper" in line]) == 2


def test_a_plain_setup_call_and_an_unimported_name_mount_nothing_and_report_nothing(tmp_path):
    order = _tree(
        tmp_path,
        "from setup_mod import setup\n\nsetup(app)\nbuiltin_thing(app)\n",
        setup_mod="def setup(app):\n    app.add_middleware(object)\n",
    )
    assert _paths(order) == [] and not order.unresolved


def test_a_nested_helper_is_followed(tmp_path):
    order = _tree(
        tmp_path,
        "from outer_mod import outer\n\nouter(app)\n",
        outer_mod="from inner_mod import inner\n\n\ndef outer(app):\n    inner(app)\n",
        inner_mod="from ra import router as ra\n\n\ndef inner(app):\n    app.include_router(ra, prefix='/api')\n",
        ra=_ROUTER.format(p="a"),
    )
    assert _paths(order) == ["/api/a/{x}"] and not order.unresolved


def test_a_chain_deeper_than_the_bound_is_reported(tmp_path):
    chain = {f"h{i}": f"from h{i + 1} import h{i + 1}\n\n\ndef h{i}(app):\n    h{i + 1}(app)\n" for i in range(1, 7)}
    chain["h7"] = "def h7(app):\n    pass\n"
    order = _tree(tmp_path, "from h1 import h1\n\nh1(app)\n", **chain)
    _paths(order)
    assert any("nested deeper" in line for line in order.unresolved)


def test_a_non_literal_prefix_inside_a_helper_is_reported_not_blanked(tmp_path):
    order = _tree(
        tmp_path,
        "from mounts import mount\n\nmount(app)\n",
        mounts=(
            "from ra import router as ra\nPREFIX = '/api'\n\n\n"
            "def mount(app):\n    app.include_router(ra, prefix=PREFIX)\n"
        ),
        ra=_ROUTER.format(p="a"),
    )
    assert _paths(order) == []
    assert any("is not a literal" in line for line in order.unresolved)


def test_a_helper_whose_app_parameter_is_not_named_app_mounts_without_unresolved(tmp_path):
    order = _tree(
        tmp_path,
        "from mounts import mount\n\nmount(app)\n",
        mounts="from rb import router as rb\n\n\ndef mount(application):\n    application.include_router(rb, prefix='/api')\n",
        rb=_ROUTER.format(p="b"),
    )
    assert _paths(order) == ["/api/b/{x}"] and not order.unresolved


def test_an_uncalled_nested_function_in_a_helper_mounts_nothing(tmp_path):
    order = _tree(
        tmp_path,
        "from mounts import mount\n\nmount(app)\n",
        mounts=(
            "from ra import router as ra\nfrom rb import router as rb\n\n\n"
            "def mount(app):\n"
            "    def unused(app):\n        app.include_router(ra, prefix='/api')\n"
            "    app.include_router(rb, prefix='/api')\n"
        ),
        ra=_ROUTER.format(p="a"),
        rb=_ROUTER.format(p="b"),
    )
    assert _paths(order) == ["/api/b/{x}"] and not order.unresolved


def test_a_router_parameter_include_outside_a_mount_helper_is_reported_not_skipped(tmp_path):
    order = _tree(
        tmp_path,
        "from mounts import mount\n\nmount(app)\n",
        mounts=(
            "from rb import router as rb\n\n\ndef mount(app):\n    app.include_router(rb, prefix='/api')\n\n\n"
            "def attach(router):\n    router.include_router(rb)\n"
        ),
        rb=_ROUTER.format(p="b"),
    )
    assert _paths(order) == ["/api/b/{x}"]
    assert any("include_router(rb) unresolved" in line for line in order.unresolved)


def test_a_called_closure_in_a_helper_keeps_its_mount(tmp_path):
    order = _tree(
        tmp_path,
        "from mounts import mount\n\nmount(app)\n",
        mounts=(
            "from rb import router as rb\n\n\ndef mount(app):\n"
            "    def inner():\n        app.include_router(rb, prefix='/api')\n    inner()\n"
        ),
        rb=_ROUTER.format(p="b"),
    )
    assert _paths(order) == ["/api/b/{x}"] and not order.unresolved


def test_a_closure_mounts_where_it_is_called_not_where_it_is_defined(tmp_path):
    order = _tree(
        tmp_path,
        "from mounts import mount\n\nmount(app)\n",
        mounts=(
            "from ra import router as ra\nfrom rb import router as rb\n\n\ndef mount(app):\n"
            "    def inner():\n        app.include_router(rb, prefix='/api')\n"
            "    app.include_router(ra, prefix='/api')\n    inner()\n"
        ),
        ra=_ROUTER.format(p="a"),
        rb=_ROUTER.format(p="b"),
    )
    assert _paths(order) == ["/api/a/{x}", "/api/b/{x}"] and not order.unresolved


def test_an_uncalled_closure_mounts_nothing(tmp_path):
    order = _tree(
        tmp_path,
        "from mounts import mount\n\nmount(app)\n",
        mounts=(
            "from ra import router as ra\nfrom rb import router as rb\n\n\ndef mount(app):\n"
            "    def inner():\n        app.include_router(rb, prefix='/api')\n"
            "    app.include_router(ra, prefix='/api')\n"
        ),
        ra=_ROUTER.format(p="a"),
        rb=_ROUTER.format(p="b"),
    )
    assert _paths(order) == ["/api/a/{x}"]


def test_an_assignment_in_a_nested_scope_does_not_make_the_closure_another_app(tmp_path):
    order = _tree(
        tmp_path,
        "from mounts import mount\n\nmount(app)\n",
        mounts=(
            "from rb import router as rb\n\n\ndef mount(app):\n"
            "    def inner():\n        def unused():\n            app = None\n"
            "        app.include_router(rb, prefix='/api')\n    inner()\n"
        ),
        rb=_ROUTER.format(p="b"),
    )
    assert _paths(order) == ["/api/b/{x}"] and not order.unresolved


def test_a_same_named_function_in_another_module_is_not_the_mount_helper(tmp_path):
    order = _tree(
        tmp_path,
        "from mounts import mount\n\nmount(app)\n",
        mounts="from rb import router as rb\n\n\ndef mount(app):\n    app.include_router(rb, prefix='/api')\n",
        other="from rb import router as rb\n\n\ndef mount(router):\n    router.include_router(rb)\n",
        rb=_ROUTER.format(p="b"),
    )
    assert _paths(order) == ["/api/b/{x}"]
    assert any("other:" in line and "include_router(rb) unresolved" in line for line in order.unresolved)


def test_a_deep_expression_around_an_include_does_not_hit_the_recursion_limit(tmp_path):
    deep = " + ".join(["1"] * 3000)
    order = _tree(
        tmp_path,
        "from rb import router as rb\n\napp.include_router(rb, prefix='/api')\n",
        rb=_ROUTER.format(p="b"),
        deep=f"from rb import router as rb\n\n\ndef f(router):\n    x = {deep}\n    router.include_router(rb)\n",
    )
    assert _paths(order) == ["/api/b/{x}"]
    assert any("deep:" in line for line in order.unresolved)


def test_route_order_uses_the_canonical_rule_plus_its_directory_rule():
    assert is_test_path(Path("api/x_test.py")) and is_test_path(Path("tests/helpers.py"))
    assert is_test_path(Path("api/conftest.py")) and not is_test_path(Path("api/users.py"))
