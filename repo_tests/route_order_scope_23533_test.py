# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every mount shape in ``main.py`` or a helper is counted in order or reported, never dropped (#23533)."""

from __future__ import annotations

from pathlib import Path

from repo_tests._route_order import RouteOrder, slm_routes

_ROUTER = (
    "from fastapi import APIRouter\n\n"
    'router = APIRouter(prefix="/{p}")\n\n\n'
    '@router.get("/{{x}}")\n'
    "async def h(x): ...\n"
)
_IMPORTS = "from ra import router as ra\nfrom rb import router as rb\n\n"
_NOT_FOLLOWED = "mount inside nested def/lambda not followed"


def _run(root: Path, main: str, **modules: str) -> tuple[list[str], list[str]]:
    (root / "main.py").write_text(main, encoding="utf-8")
    mods = {"ra": _ROUTER.format(p="a"), "rb": _ROUTER.format(p="b"), **modules}
    for dotted, text in mods.items():
        (root / f"{dotted}.py").write_text(text, encoding="utf-8")
    order = RouteOrder(root)
    return [r.path for r in slm_routes(order)], order.unresolved


def test_a_called_def_in_main_mounts_where_it_is_called(tmp_path):
    main = (
        _IMPORTS
        + "def reg():\n    app.include_router(rb, prefix='/api')\n\napp.include_router(ra, prefix='/api')\nreg()\n"
    )
    paths, unresolved = _run(tmp_path, main)
    assert paths == ["/api/a/{x}", "/api/b/{x}"] and not unresolved


def test_an_uncalled_unreferenced_def_in_main_mounts_nothing(tmp_path):
    main = _IMPORTS + "def reg():\n    app.include_router(rb, prefix='/api')\n\napp.include_router(ra, prefix='/api')\n"
    paths, unresolved = _run(tmp_path, main)
    assert paths == ["/api/a/{x}"] and not unresolved


def test_a_def_in_main_that_is_referenced_not_called_is_reported(tmp_path):
    main = (
        _IMPORTS
        + "def reg():\n    app.include_router(rb, prefix='/api')\n\nhooks = [reg]\napp.include_router(ra, prefix='/api')\n"
    )
    paths, unresolved = _run(tmp_path, main)
    assert paths == ["/api/a/{x}"] and any(_NOT_FOLLOWED in line for line in unresolved)


def test_a_lambda_that_mounts_in_main_is_reported(tmp_path):
    main = _IMPORTS + "reg = lambda: app.include_router(rb, prefix='/api')\napp.include_router(ra, prefix='/api')\n"
    paths, unresolved = _run(tmp_path, main)
    assert paths == ["/api/a/{x}"] and any(_NOT_FOLLOWED in line for line in unresolved)


def test_a_lambda_that_mounts_on_its_own_app_parameter_is_reported(tmp_path):
    main = (
        _IMPORTS
        + "reg = lambda app: app.include_router(rb, prefix='/api')\napp.include_router(ra, prefix='/api')\nreg(app)\n"
    )
    paths, unresolved = _run(tmp_path, main)
    assert paths == ["/api/a/{x}"] and any(_NOT_FOLLOWED in line for line in unresolved)


def test_a_method_that_mounts_on_the_app_is_reported_and_one_that_does_not_is_not(tmp_path):
    main = _IMPORTS + "class C:\n    def go(self):\n        {body}\n\napp.include_router(ra, prefix='/api')\nC().go()\n"
    paths, unresolved = _run(tmp_path, main.format(body="app.include_router(rb, prefix='/api')"))
    assert paths == ["/api/a/{x}"] and any(_NOT_FOLLOWED in line for line in unresolved)
    paths, unresolved = _run(tmp_path, main.format(body="return ra"))
    assert paths == ["/api/a/{x}"] and not unresolved


def test_a_mount_in_the_default_of_a_method_is_followed_and_not_reported_too(tmp_path):
    header = "class C:\n    def go(self, result=app.include_router(rb, prefix='/api')):\n        return result\n\n"
    paths, unresolved = _run(tmp_path, _IMPORTS + header + "app.include_router(ra, prefix='/api')\n")
    assert paths == ["/api/b/{x}", "/api/a/{x}"] and not unresolved


def test_a_mount_in_the_default_of_a_lambda_is_followed_and_not_reported_too(tmp_path):
    main = "reg = lambda result=app.include_router(rb, prefix='/api'): result\napp.include_router(ra, prefix='/api')\n"
    paths, unresolved = _run(tmp_path, _IMPORTS + main)
    assert paths == ["/api/b/{x}", "/api/a/{x}"] and not unresolved


def test_a_lambda_with_no_mount_in_main_reports_nothing(tmp_path):
    main = _IMPORTS + "key = lambda x: x\napp.include_router(ra, prefix='/api')\n"
    paths, unresolved = _run(tmp_path, main)
    assert paths == ["/api/a/{x}"] and not unresolved


def test_a_lambda_that_mounts_inside_a_helper_is_reported(tmp_path):
    helper = (
        _IMPORTS
        + "def mount(app):\n    reg = lambda: app.include_router(rb, prefix='/api')\n    app.include_router(ra, prefix='/api')\n"
    )
    paths, unresolved = _run(tmp_path, "from mounts import mount\n\nmount(app)\n", mounts=helper)
    assert paths == ["/api/a/{x}"] and any(_NOT_FOLLOWED in line for line in unresolved)


def test_a_nested_def_handed_the_app_is_followed(tmp_path):
    helper = (
        _IMPORTS
        + "def mount(app):\n    def inner(application):\n        application.include_router(rb, prefix='/api')\n"
        + "    app.include_router(ra, prefix='/api')\n    inner(app)\n"
    )
    paths, unresolved = _run(tmp_path, "from mounts import mount\n\nmount(app)\n", mounts=helper)
    assert paths == ["/api/a/{x}", "/api/b/{x}"] and not unresolved


def test_a_nested_def_never_handed_the_app_mounts_nothing_and_its_include_is_reported(tmp_path):
    helper = (
        _IMPORTS
        + "def mount(app):\n    def inner(application):\n        application.include_router(rb, prefix='/api')\n"
        + "    app.include_router(ra, prefix='/api')\n    inner(object())\n"
    )
    paths, unresolved = _run(tmp_path, "from mounts import mount\n\nmount(app)\n", mounts=helper)
    assert paths == ["/api/a/{x}"] and any("include_router(rb) unresolved" in line for line in unresolved)
