# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The include walk ends, and a file's own routers carry their parents' prefixes (#12745)."""

import ast

from autobot_shared.api_routing.router_mounts import served_mounts
from autobot_shared.api_routing.router_prefixes import declared_router_prefixes, own_router_prefix


def _backend(root, **modules):
    (root / "api").mkdir()
    for name, source in modules.items():
        (root / "api" / f"{name}.py").write_text(source, encoding="utf-8")
    return root


def test_a_re_export_that_leads_back_ends_the_walk(tmp_path):
    backend = _backend(
        tmp_path,
        hub="from api import helpers\nrouter = APIRouter()\nrouter.include_router(helpers.router)\n",
        helpers="from .hub import router\n",
    )

    assert served_mounts(backend, [("api.hub", "/reg")]) == {backend / "api" / "hub.py": ["/reg"]}


def test_a_router_not_named_router_is_read_from_its_own_module(tmp_path):
    """``helpers.py`` imports the hub's router back; its own router must not be taken for that one."""
    backend = _backend(
        tmp_path,
        hub=(
            "from api.helpers import first_router, second_router\n"
            'router = APIRouter(prefix="/hub")\n'
            "router.include_router(first_router)\n"
            "router.include_router(second_router)\n"
        ),
        helpers="from .hub import router\nfirst_router = APIRouter()\nsecond_router = APIRouter()\n",
    )

    found = served_mounts(backend, [("api.hub", "/reg")])

    assert found == {backend / "api" / "hub.py": ["/reg"], backend / "api" / "helpers.py": ["/reg/hub"]}


def test_an_indented_import_is_read(tmp_path):
    backend = _backend(
        tmp_path,
        hub="router = APIRouter()\ntry:\n    from api import extra\n    router.include_router(extra.router)\n"
        "except ImportError:\n    pass\n",
        extra="router = APIRouter()\n",
    )

    assert served_mounts(backend, [("api.hub", "/reg")])[backend / "api" / "extra.py"] == ["/reg"]


def test_routers_of_one_file_compose_their_prefixes():
    source = (
        'router = APIRouter(prefix="/x")\n'
        'sub = APIRouter(prefix="/s")\n'
        "leaf = APIRouter()\n"
        "router.include_router(sub)\n"
        'router.include_router(sub, prefix="/again")\n'
        'sub.include_router(leaf, prefix="/l")\n'
    )

    found = declared_router_prefixes(ast.parse(source))

    assert found == {"router": ["/x"], "sub": ["/x/s", "/x/again/s"], "leaf": ["/x/s/l", "/x/again/s/l"]}


def test_own_router_prefix_of_a_file_that_does_not_parse_is_the_first_one():
    assert own_router_prefix('router = APIRouter(prefix="/x")\ndef broken(:\n', "router") == "/x"
