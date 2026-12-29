# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A managed checkout is read, listed and removed through its own source (#12358).

``data/code-sources`` holds one checkout per registered source.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import analytics_dfa, analytics_performance
from api.analytics_bug_prediction_scope import contained_files
from api.analytics_performance_files import get_files_to_analyze
from api.codebase_analytics import index_target, source_paths, source_service, source_storage
from api.codebase_analytics.endpoints import environment, ownership, shared
from api.codebase_analytics.endpoints import sources as sources_ep
from api.codebase_analytics.file_counter import _count_scannable_files_sync
from api.codebase_analytics.source_models import CodeSource, CodeSourceCreateRequest, SourceAccess
from autobot_shared.security import path_validator
from code_analysis.src.env_analyzer import EnvironmentAnalyzer
from code_analysis.src.ownership_analyzer import OwnershipAnalyzer
from code_intelligence.python_files import discover_files
from initialization import code_graph_backfill
from llc.services import findings_gather
from utils.file_categorization import SKIP_DIRS, is_skipped_path

_GET_SOURCE = "api.codebase_analytics.source_storage.get_source"


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A project root with alice's managed checkout in it and one ordinary module beside it."""
    root = tmp_path / "install"
    base = root / "data" / "code-sources"
    (base / "alice-src").mkdir(parents=True)
    (base / "alice-src" / "module.py").write_text("y = 1\n", encoding="utf-8")
    (root / "backend").mkdir()
    (root / "backend" / "app.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(source_paths, "CODE_SOURCES_BASE", base)
    monkeypatch.setattr(path_validator, "project_root", lambda: root)
    monkeypatch.setattr(path_validator, "PROJECT_ALLOWED_ROOTS", (str(root),))
    return root


@pytest.fixture
def base(root):
    return root / "data" / "code-sources"


def _write_modules(directory, count) -> None:
    for number in range(count):
        (directory / f"extra_{number}.py").write_text("x = 1\n", encoding="utf-8")


def _local(path, source_id="bob-src") -> CodeSource:
    return CodeSource(id=source_id, name="b", source_type="local", clone_path=str(path), owner_id="bob")


async def _register(path):
    save = AsyncMock(return_value=True)
    with (
        patch("auth_middleware.get_current_user", AsyncMock(return_value={"id": "bob"})),
        patch.object(sources_ep, "save_source", save),
        patch.object(sources_ep, "_trigger_indexing", AsyncMock()) as trigger,
    ):
        request = CodeSourceCreateRequest(name="b", source_type="local", repo=str(path))
        try:
            response = await sources_ep.create_code_source(request, http_request=object())
        except HTTPException as exc:
            response = exc
    return response.status_code, save, trigger


class TestRegistration:
    @pytest.mark.parametrize(
        "relative", ["alice-src", ".", "alice-src/sub", "../code-sources/alice-src", "x/../alice-src", "not-there-yet"]
    )
    async def test_a_path_in_the_managed_directory_is_refused(self, base, relative):
        status, save, trigger = await _register(f"{base}/{relative}")
        assert status == 400
        save.assert_not_awaited()
        trigger.assert_not_awaited()

    async def test_a_link_to_a_managed_checkout_is_refused(self, base, tmp_path):
        (tmp_path / "innocent").symlink_to(base / "alice-src", target_is_directory=True)
        status, save, _ = await _register(tmp_path / "innocent")
        assert status == 400
        save.assert_not_awaited()

    async def test_an_ordinary_directory_and_the_project_root_still_register(self, root):
        for path in (root / "backend", root):
            status, _, trigger = await _register(path)
            assert status == 201
            trigger.assert_awaited_once()


class TestDelete:
    async def _delete(self, monkeypatch, source) -> bool:
        monkeypatch.setattr(source_storage, "delete_source", AsyncMock(return_value=True))
        monkeypatch.setattr(source_service, "_purge_source_index", AsyncMock(return_value=True))
        monkeypatch.setattr(source_service, "_clean_up_after_delete", AsyncMock())
        return await source_service.delete_source_and_cleanup(source.id, source=source)

    @pytest.mark.parametrize("relative", ["alice-src", "."])
    async def test_a_record_that_points_at_another_checkout_deletes_only_itself(self, monkeypatch, base, relative):
        assert await self._delete(monkeypatch, _local(base / relative)) is True
        assert (base / "alice-src" / "module.py").is_file()

    async def test_a_local_directory_is_never_deleted(self, monkeypatch, root):
        assert await self._delete(monkeypatch, _local(root / "backend")) is True
        assert (root / "backend" / "app.py").is_file()

    async def test_a_source_still_deletes_its_own_checkout(self, monkeypatch, base):
        assert await self._delete(monkeypatch, _local(base / "alice-src", source_id="alice-src")) is True
        assert not (base / "alice-src").exists()
        assert base.is_dir()


class TestAStoredRecordThatPointsAtAnotherCheckout:
    """A stored record is held to the same rule as a new one."""

    async def test_it_resolves_to_no_checkout(self, base):
        with patch(_GET_SOURCE, AsyncMock(return_value=_local(base / "alice-src"))):
            assert await shared.resolve_source_root("bob-src") is None
            with pytest.raises(HTTPException) as exc:
                await index_target._resolve_source_path("bob-src")
        assert exc.value.status_code == 404

    async def test_the_owning_source_still_resolves(self, base):
        with patch(_GET_SOURCE, AsyncMock(return_value=_local(base / "alice-src", source_id="alice-src"))):
            assert await shared.resolve_source_root("alice-src") == base / "alice-src"
            assert await index_target._resolve_source_path("alice-src") == str(base / "alice-src")

    async def test_sync_refuses_it(self, base):
        with (
            patch.object(sources_ep, "get_source", AsyncMock(return_value=_local(base / "alice-src"))),
            patch.object(sources_ep, "_trigger_indexing", AsyncMock()) as trigger,
            pytest.raises(HTTPException) as exc,
        ):
            await sources_ep.sync_code_source("bob-src")
        assert exc.value.status_code == 400
        trigger.assert_not_awaited()

    async def test_the_startup_backfill_leaves_it_out(self, base):
        stored = [_local(base / "alice-src"), _local(base / "alice-src", source_id="alice-src")]
        with (
            patch("api.codebase_analytics.source_storage.list_sources", AsyncMock(return_value=stored)),
            patch("api.codebase_analytics.code_graph_queries.graphed_source_ids", AsyncMock(return_value=set())),
        ):
            assert [s.id for s in await code_graph_backfill.sources_missing_a_graph()] == ["alice-src"]

    async def test_its_owner_may_remove_it_but_not_read_it(self, base):
        with patch(_GET_SOURCE, AsyncMock(return_value=_local(base / "alice-src"))):
            with pytest.raises(HTTPException) as exc:
                await shared.authorize_source_access("bob-src", {"id": "bob"})
            await shared.authorize_source_access("bob-src", {"id": "bob"}, removal=True)
            with pytest.raises(HTTPException):
                await shared.authorize_source_access("bob-src", {"id": "carol"}, removal=True)
        assert exc.value.status_code == 404

    @pytest.mark.parametrize(("method", "refused"), [("GET", True), ("DELETE", False)])
    async def test_the_router_dependency_tells_a_removal_from_a_read(self, base, method, refused):
        request = SimpleNamespace(method=method, path_params={"source_id": "bob-src"}, query_params={})
        with (
            patch("auth_middleware.get_current_user", AsyncMock(return_value={"id": "bob"})),
            patch(_GET_SOURCE, AsyncMock(return_value=_local(base / "alice-src"))),
        ):
            if refused:
                with pytest.raises(HTTPException):
                    await shared.require_source_access(request)
            else:
                await shared.require_source_access(request)

    async def test_a_findings_scan_takes_it_for_no_source(self, base):
        with patch(_GET_SOURCE, AsyncMock(return_value=_local(base / "alice-src"))):
            assert await findings_gather._get_source("bob-src") is None


class TestARequestThatNamesAPath:
    def test_a_development_index_root_in_the_managed_directory_is_refused(self, root, base):
        for path in (base, base / "alice-src"):
            with pytest.raises(HTTPException) as exc:
                index_target._resolve_root_path(str(path))
            assert exc.value.status_code == 400
        assert index_target._resolve_root_path(str(root)) == str(root.resolve())

    def test_the_project_path_check_refuses_a_managed_file(self, root, base):
        with pytest.raises(ValueError, match="outside allowed directories"):
            path_validator.validate_project_path(str(base / "alice-src" / "module.py"), must_exist=True)
        app = root / "backend" / "app.py"
        assert path_validator.validate_project_path(str(app), must_exist=True) == app.resolve()

    async def test_a_performance_analysis_of_a_checkout_file_is_a_400(self, base):
        module = str(base / "alice-src" / "module.py")
        with pytest.raises(HTTPException) as refusal:
            await analytics_performance.analyze_path(path=module, include_ast=False, admin_check=True)
        assert (refusal.value.status_code, refusal.value.detail) == (400, "Invalid or inaccessible file path")

    async def test_a_data_flow_analysis_of_a_checkout_file_is_a_400(self, base):
        request = analytics_dfa.DFAAnalyzeFileRequest(file_path=str(base / "alice-src" / "module.py"))
        with pytest.raises(HTTPException) as refusal:
            await analytics_dfa.analyze_file(request, admin_check=True)
        assert (refusal.value.status_code, refusal.value.detail) == (400, "Invalid or inaccessible file path")

    async def test_a_source_above_the_checkouts_does_not_open_them(self, root):
        inside = "data/code-sources/alice-src"
        with patch(_GET_SOURCE, AsyncMock(return_value=_local(root))):
            with pytest.raises(HTTPException) as scan:
                await shared.scan_path_in_source("bob-src", inside)
            with pytest.raises(HTTPException) as bind:
                await shared.bind_root_to_source("bob-src", inside)
            with pytest.raises(ValueError):
                await shared.confirm_scan_dir_in_source("bob-src", str(root / inside))
            assert await shared.scan_path_in_source("bob-src", "backend") == str((root / "backend").resolve())
        assert (scan.value.status_code, bind.value.status_code) == (404, 404)
        for refusal in (ownership._validate_path_security, environment._validate_env_path_security):
            assert refusal(str(root / inside), str(root)) is not None
            assert refusal(str(root / "backend"), str(root)) is None


class TestScansOfAParentLeaveTheCheckoutsOut:
    def test_the_skip_list_names_the_managed_directory(self):
        assert path_validator.CODE_SOURCES_DIR_NAME in SKIP_DIRS

    def test_a_checkout_is_skipped_from_above_and_read_as_its_own_root(self, root, base):
        module = base / "alice-src" / "module.py"
        assert is_skipped_path(module, root)
        assert is_skipped_path(module, root / "data")
        assert not is_skipped_path(module, base / "alice-src")

    async def test_scanners_find_the_files_of_a_source_scanned_as_its_own_root(self, root, base):
        """The checkout's parent directory carries a skipped name; the scan root's own ancestry must not count."""
        own = base / "alice-src"
        assert _count_scannable_files_sync(own) == (1, [own / "module.py"])
        assert await get_files_to_analyze(own) == [own / "module.py"]
        assert list(contained_files(own, own.rglob("*.py"))) == [own / "module.py"]
        assert not EnvironmentAnalyzer._should_skip_file(None, own / "module.py", own)

    async def test_the_same_scanners_leave_it_out_from_above(self, root, base):
        app = root / "backend" / "app.py"
        module = base / "alice-src" / "module.py"
        assert _count_scannable_files_sync(root) == (1, [app])
        assert await get_files_to_analyze(root) == [app]
        assert list(contained_files(root, root.rglob("*.py"))) == [app]
        assert EnvironmentAnalyzer._should_skip_file(None, module, root)

    async def test_skipped_files_do_not_use_up_the_analysis_file_limit(self, root, base):
        _write_modules(base / "alice-src", 120)
        _write_modules(root / "backend", 120)

        found = await get_files_to_analyze(root)

        assert len(found) == 100
        assert {path.parent for path in found} == {root / "backend"}

    def test_a_caller_supplied_exclude_list_does_not_bring_them_back(self, root):
        assert discover_files(root, ("*.py",), ["x"]) == [root / "backend" / "app.py"]

    @pytest.mark.parametrize("analyzer", [EnvironmentAnalyzer, OwnershipAnalyzer])
    def test_a_glob_or_a_link_does_not_lead_out_of_the_root(self, base, analyzer):
        own = base / "bob-src"
        own.mkdir()
        (own / "kept.py").write_text("z = 1\n", encoding="utf-8")
        (own / "linked.py").symlink_to(base / "alice-src" / "module.py")
        found = {*own.glob("../*/**/*.py"), *own.glob("*.py")}
        assert len(found) > 2
        kept = {f.resolve() for f in found if not analyzer._should_skip_file(None, f, own)}
        assert kept == {(own / "kept.py").resolve()}
        assert shared.source_python_files(own) == [own / "kept.py"]


class TestListing:
    @pytest.fixture
    def registry(self, monkeypatch):
        records = {
            s.id: s
            for s in (
                CodeSource(id="a-private", name="a", owner_id="alice", access=SourceAccess.PRIVATE),
                CodeSource(id="a-public", name="a", owner_id="alice", access=SourceAccess.PUBLIC),
                CodeSource(id="b-private", name="b", owner_id="bob", access=SourceAccess.PRIVATE),
            )
        }
        redis = AsyncMock()
        redis.smembers = AsyncMock(return_value={i.encode() for i in records})
        monkeypatch.setattr(source_storage, "get_async_redis_client", AsyncMock(return_value=redis))
        monkeypatch.setattr(source_storage, "get_source", AsyncMock(side_effect=records.get))

    @pytest.mark.parametrize(
        ("user", "expected"),
        [
            ({"id": "bob"}, {"a-public", "b-private"}),
            ({"sub": "mallory", "role": "admin"}, {"a-public"}),
            ({"username": "service:slm", "service": True}, {"a-private", "a-public", "b-private"}),
        ],
        ids=["owner", "no-derivable-id", "service-key"],
    )
    async def test_the_list_and_the_summaries_hold_only_what_the_caller_may_access(self, registry, user, expected):
        with patch("auth_middleware.get_current_user", AsyncMock(return_value=user)):
            listed = json.loads((await sources_ep.list_code_sources(object())).body)
            summaries = json.loads((await sources_ep.get_all_source_summaries(object())).body)
        assert {s["id"] for s in listed["sources"]} == expected
        assert set(summaries["summaries"]) == expected
