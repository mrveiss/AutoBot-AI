# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``route_query_params``, shared by ``sdk_request_url_test.py`` and
``sdk_request_signature_params_test.py`` (#15187).

Lives here rather than in ``sdk_request_shared.py`` alongside the plain
constants and functions those two files import: pytest finds a fixture by
scanning ``conftest.py``, not by an import being referenced elsewhere as an
expression, and the local ``autoflake`` pre-commit hook
(``.pre-commit-config.yaml``, unscoped to ``repo_tests/``) removes any import
it cannot see used that way. Importing a fixture by name into a second test
module for reuse -- the usual way to share one without a ``conftest.py`` --
would be stripped on the next commit; a fixture defined here needs no import
in either test module at all.
"""

from __future__ import annotations

import fcntl
import hashlib
import importlib
import subprocess
import tempfile
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from autobot_shared.api_routing import router_prefixes as routing
from autobot_shared.isolated_git import isolated_git_env

#: Backend modules serving the paths ``SDK_REQUESTS`` (``sdk_request_shared.py``)
#: names. Only these are imported, so the oracle costs one small app rather
#: than the whole backend.
#:
#: This list cannot go stale unnoticed: the app built from it is asked for every
#: path in ``SDK_REQUESTS``, so a module missing here shows up as a path the spec
#: does not contain, and ``test_every_sdk_request_path_is_in_the_query_oracle``
#: (``sdk_request_url_test.py``) fails naming it.
SERVING_MODULES: tuple[str, ...] = (
    "api.agent",
    "api.agent_config",
    "api.analytics",
    "api.chat_sessions",
    "api.knowledge",
    "api.knowledge_search",
)


@pytest.fixture
def empty_repo(tmp_path: Path) -> Path:
    """An initialised git repository containing nothing.

    A bare `tmp_path` is not this: a discovery that shells out to `git ls-files`
    fails there with `GitEnumerationFailed` *before* `Reach._require` runs, so the
    test would accept "the sweep could not run" in place of "the floor rejected
    an empty sweep" — proving the guard is loud without proving its floor binds.
    An initialised repository lets the sweep succeed and return nothing, which is
    the case the floor exists for.
    """
    subprocess.run(
        ["git", "init", "--quiet", str(tmp_path)],
        check=True,
        capture_output=True,
        env=isolated_git_env(),
    )
    return tmp_path


@pytest.fixture(scope="module")
def route_query_params() -> dict[tuple[str, str], frozenset[str]]:
    """``(METHOD, path template) -> declared query parameter names``.

    Built through ``fastapi.openapi.utils.get_openapi`` on an app that mounts the
    modules above exactly as ``app_factory`` mounts them -- ``/api`` + the prefix
    ``initialization/router_registry`` gives that module. Deliberately **not** a
    walk over ``router.routes``: from ``fastapi>=0.139`` ``include_router`` records
    an opaque wrapper instead of copying the child's routes onto the parent, so a
    flat walk finds almost nothing and every assertion over it passes vacuously.
    CI pins 0.141.1 and a development checkout may resolve below 0.139, so a local
    pass would prove nothing about the runner (#15091, #15093). ``get_openapi`` is
    the view FastAPI itself serves ``/openapi.json`` from and answers the same on
    both shapes.

    The mount prefixes are read from the registry rather than written here, so a
    router that moves is followed rather than silently mismatched.

    ``scope="module"``: each test module that requests this fixture builds its
    own copy (this file is now shared by two), rather than the one build the
    single original file used to get -- a small, deliberate cost of the split.
    """
    spec = _serving_openapi()
    declared: dict[tuple[str, str], frozenset[str]] = {}
    for path, operations in spec.get("paths", {}).items():
        for verb, operation in operations.items():
            names = {p["name"] for p in operation.get("parameters", []) if p.get("in") == "query"}
            declared[(verb.upper(), path)] = frozenset(names)

    assert declared, "the oracle enumerated no routes at all; every assertion below would pass vacuously"
    assert any(names for names in declared.values()), (
        "no route in the oracle declares a single query parameter. Either the mounted set is wrong or "
        "the parameter extraction is -- an oracle where everything accepts nothing cannot detect a wrong name."
    )
    return declared


def _serving_openapi() -> dict:
    """The OpenAPI document for exactly the modules in ``SERVING_MODULES``.

    Shared by ``route_query_params`` and ``route_request_bodies`` (#15057): both
    read different sections of the same document, and building it twice from two
    copies of the mount loop is how the query oracle and the body oracle would
    come to describe two different applications.
    """
    # Imported here rather than at module scope, and that is load-bearing for
    # every OTHER test in ``repo_tests/``: pytest imports this ``conftest.py``
    # before collecting any file in the directory, so a module-level
    # ``from fastapi import ...`` made FastAPI a hard dependency of running a
    # single unrelated guard -- ``pytest repo_tests/some_other_test.py`` exited
    # 4 with "module 'fastapi' is not installed" on any checkout without the
    # backend's dependencies, which is what a frontend CI job has (#14781).
    # The two fixtures that need it are the only consumers, and they reach it
    # through here.
    from fastapi import FastAPI
    from fastapi.openapi.utils import get_openapi

    # `sdk_request_shared` imports `httpx` and `autobot_sdk` at module scope, so
    # it belongs in here for the same reason FastAPI does -- and it is the reason
    # the first fix was not enough: moving one import exposed the next one down
    # the chain, and CI reported `ModuleNotFoundError: No module named 'httpx'`
    # from the same line of the same conftest. The condition is not "fastapi is
    # missing", it is "only pytest is installed", and every module-level import
    # here has to answer to that (#14781).
    from repo_tests.sdk_request_shared import _BACKEND, _BACKEND_API_ROOT

    mounts = _served_mount_prefixes(_BACKEND)
    app = FastAPI()
    for module_path in SERVING_MODULES:
        assert module_path in mounts, f"{module_path} is not served through initialization/router_registry"
        app.include_router(
            importlib.import_module(module_path).router, prefix=f"{_BACKEND_API_ROOT}{mounts[module_path]}"
        )
    return get_openapi(title="sdk-request-oracle", version="1", routes=app.routes)


def _served_mount_prefixes(backend) -> dict[str, str]:
    """``dotted module -> mount prefix`` for every router the backend serves.

    A registry entry gives its own prefix; a router reached only through another
    router's ``include_router`` -- ``api.chat_sessions`` is mounted solely by
    ``api/chat.py`` since #17325 removed its duplicate registry entry -- takes the
    prefix ``routing.resolve_registry_targets`` resolves for it. The included
    module is mounted on its own rather than through its parent, so the oracle
    still imports only ``SERVING_MODULES`` and not the parent's dependency tree.
    """
    registry = dict(routing.registry_entries(backend / "initialization" / "router_registry"))
    assert registry, "the router registry parsed no entries -- the oracles below would have nothing to mount"
    mounts = dict(registry)
    for path, prefix in routing.resolve_registry_targets(backend, registry.items()).items():
        mounts.setdefault(".".join(path.relative_to(backend).with_suffix("").parts), prefix)
    return mounts


def _body_fields(schema: dict, components: dict) -> tuple[frozenset[str], frozenset[str]] | None:
    """``(declared field names, required field names)`` for one body schema.

    ``None`` for a body the route declares as a bare object -- ``add_text``
    takes ``request: dict``, so FastAPI publishes ``additionalProperties: True``
    with no properties at all and the schema constrains nothing. Reporting that
    as "declares no fields" would make every key the SDK sends look wrong; the
    honest answer is that this oracle cannot judge it.
    """
    if "$ref" in schema:
        return _body_fields(components[schema["$ref"].rsplit("/", 1)[-1]], components)
    properties = schema.get("properties")
    if properties is None:
        return None
    return frozenset(properties), frozenset(schema.get("required", ()))


@pytest.fixture(scope="module")
def route_request_bodies() -> dict[tuple[str, str], tuple[str, frozenset[str] | None, frozenset[str]]]:
    """``(METHOD, path template) -> (media type, declared fields, required fields)``.

    The backend's own request models, read the way FastAPI publishes them, so a
    schema change fails in the guard rather than at a caller (#15057 AC4). Only
    routes that declare a request body appear; ``declared fields`` is ``None``
    for a body the route types as a bare object (see :func:`_body_fields`).

    The media type is carried because it is part of the contract and a wrong one
    is a 422 no field-name comparison can see: ``POST /api/agent/execute_command``
    mixes ``Form`` with a ``dict`` body parameter, so FastAPI publishes it as
    ``application/x-www-form-urlencoded`` while every SDK method sends JSON.
    """
    spec = _serving_openapi()
    components = spec.get("components", {}).get("schemas", {})
    bodies: dict[tuple[str, str], tuple[str, frozenset[str] | None, frozenset[str]]] = {}
    for path, operations in spec.get("paths", {}).items():
        for verb, operation in operations.items():
            content = (operation.get("requestBody") or {}).get("content") or {}
            for media, entry in content.items():
                fields = _body_fields(entry.get("schema", {}), components)
                declared, required = (None, frozenset()) if fields is None else fields
                bodies[(verb.upper(), path)] = (media, declared, required)

    assert bodies, "the oracle found no route with a request body at all; every assertion below would pass vacuously"
    return bodies


_SLM_LOCALES = Path("autobot-slm-frontend") / "src" / "locales"


# Every sys.modules change the locale lifter's load makes goes through a StubSet and is undone in
# pytest_unconfigure (#13596). Created lazily: testkit is not importable by a bare-pytest runner.
_stubs = None


def _lift_main():
    """`scripts/lift_locale_translations.py`'s `main`, loaded by path (it is a script, not a package)."""
    global _stubs
    from testkit.module_stubs import StubSet

    _stubs = StubSet()
    script = repo_root() / "scripts" / "lift_locale_translations.py"
    return _stubs.real_load("lift_locale_translations", script).main


def pytest_unconfigure(config) -> None:  # noqa: ARG001
    """Undo the lifter module registration, if it was ever made."""
    if _stubs is not None:
        _stubs.restore()


@pytest.fixture(scope="session", autouse=True)
def generated_slm_locales() -> None:
    """Generate the ten untracked SLM locales ONCE per session, before any test reads them (#22744).

    Under pytest-xdist (`-n auto --dist loadscope`, ci.yml) every worker runs its own session fixture, so
    generation is serialised on an advisory lock and a worker that finds the files already current (`--check`
    passes) writes nothing. A reader therefore never sees a file mid-write: it only runs after its own
    fixture has returned, and the only writer holds the lock until it has finished.
    """
    root = repo_root()
    args = ["--app", str(_SLM_LOCALES), "--repo-root", str(root)]
    tag = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    lock_path = Path(tempfile.gettempdir()) / f"autobot-slm-locales-{tag}.lock"
    main = _lift_main()
    with open(lock_path, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if main([*args, "--check"]) != 0:
                assert main(args) == 0, "scripts/lift_locale_translations.py failed to build the SLM locales"
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
