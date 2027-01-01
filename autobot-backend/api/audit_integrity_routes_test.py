# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audit-chain routes are admin-only, and the run route is human-only (#17219)."""

import contextlib
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from api.audit import check_admin_permission, refuse_service_principal, router
from autobot_shared.audit_chain import Finding
from autobot_shared.audit_chain_writer import ChainKeyUnavailable
from services.audit.chain_watch import StartBeyondHead
from services.audit.integrity import IntegrityReport, report_summary


def _routes() -> dict[str, APIRoute]:
    return {f"{sorted(r.methods)[0]} {r.path}": r for r in router.routes if isinstance(r, APIRoute)}


def _deps(route: APIRoute) -> set:
    return {d.call for d in route.dependant.dependencies}


def _client(admin: bool = True, service: bool = False) -> TestClient:
    def _no():
        raise HTTPException(status_code=403)

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[check_admin_permission] = (lambda: True) if admin else _no
    app.dependency_overrides[refuse_service_principal] = _no if service else (lambda: None)
    return TestClient(app)


def _report(findings=()) -> IntegrityReport:
    return IntegrityReport(
        ok=not findings,
        checked_at=datetime(2026, 11, 22, tzinfo=timezone.utc),
        rows_checked=3,
        chain_started=True,
        head_seq=3,
        head_hash="h" * 64,
        pre_chain_count=2,
        unchained_count=2,
        findings=list(findings),
    )


@contextlib.contextmanager
def _head(seq: int = 3, last=None):
    session = MagicMock()
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=session)
    session_cm.__aexit__ = AsyncMock(return_value=False)
    with (
        patch("api.audit.db_session_context", return_value=session_cm),
        patch("api.audit.current_head", AsyncMock(return_value=(seq, "h" * 64))),
        patch("api.audit.last_result", AsyncMock(return_value=report_summary(last) if last else None)),
    ):
        yield


def test_the_read_route_is_admin_gated() -> None:
    assert check_admin_permission in _deps(_routes()["GET /audit/integrity"])


def test_the_run_route_is_admin_gated_and_refuses_the_service_principal() -> None:
    deps = _deps(_routes()["POST /audit/integrity/verify"])
    assert {check_admin_permission, refuse_service_principal} <= deps


@pytest.mark.parametrize(("method", "path"), [("get", "/api/audit/integrity"), ("post", "/api/audit/integrity/verify")])
def test_a_non_admin_is_refused_on_both_routes(method: str, path: str) -> None:
    with patch("api.audit.verify_now", AsyncMock()) as verify:
        assert getattr(_client(admin=False), method)(path).status_code == 403
    verify.assert_not_awaited()


def test_the_service_key_cannot_run_a_verification() -> None:
    with patch("api.audit.verify_now", AsyncMock()) as verify:
        assert _client(service=True).post("/api/audit/integrity/verify").status_code == 403
    verify.assert_not_awaited()


def test_the_read_route_returns_the_head_and_no_result_before_the_first_run() -> None:
    with _head():
        body = _client().get("/api/audit/integrity").json()
    assert body == {"last_result": None, "head_seq": 3, "head_hash": "h" * 64}


def test_the_read_route_returns_the_last_result() -> None:
    with _head(last=_report([Finding("modified_row", 2, "x")])):
        body = _client().get("/api/audit/integrity").json()
    assert body["last_result"]["ok"] is False and body["last_result"]["findings"][0]["seq"] == 2


def test_the_read_route_reads_the_result_before_the_head() -> None:
    """#22006: the audit screen reads a head below the last result as rows removed since then."""
    order: list[str] = []
    with (
        _head(),
        patch("api.audit.last_result", AsyncMock(side_effect=lambda: order.append("result"))),
        patch("api.audit.current_head", AsyncMock(side_effect=lambda _session: order.append("head") or (3, None))),
    ):
        assert _client().get("/api/audit/integrity").status_code == 200
    assert order == ["result", "head"]


def test_the_run_route_reports_findings_and_never_locks_anything_out() -> None:
    failed = _report([Finding("removed_row", 3, "gap")])
    with patch("api.audit.verify_now", AsyncMock(return_value=failed)) as verify:
        response = _client().post("/api/audit/integrity/verify", json={"from_seq": 2})
    verify.assert_awaited_once_with(2)
    assert response.status_code == 200 and response.json()["findings"] == [
        {"kind": "removed_row", "seq": 3, "detail": "gap"}
    ]


def test_the_run_route_answers_503_when_the_chain_key_is_unavailable() -> None:
    with patch("api.audit.verify_now", AsyncMock(side_effect=ChainKeyUnavailable("secret detail"))):
        response = _client().post("/api/audit/integrity/verify")
    assert response.status_code == 503
    assert response.json()["detail"] == "The audit chain key is unavailable"


def test_a_start_past_the_end_of_the_chain_is_the_callers_mistake() -> None:
    with patch("api.audit.verify_now", AsyncMock(side_effect=StartBeyondHead("ends at 3"))):
        response = _client().post("/api/audit/integrity/verify", json={"from_seq": 99})
    assert response.status_code == 422 and response.json()["detail"] == "from_seq is past the end of the audit chain"


def test_the_run_route_defaults_to_the_genesis() -> None:
    with patch("api.audit.verify_now", AsyncMock(return_value=_report())) as verify:
        assert _client().post("/api/audit/integrity/verify").status_code == 200
    verify.assert_awaited_once_with(None)


@pytest.mark.parametrize("bad", [0, -1, 2**62 + 1])
def test_from_seq_outside_its_bounds_is_refused_before_any_work(bad: int) -> None:
    with patch("api.audit.verify_now", AsyncMock()) as verify:
        assert _client().post("/api/audit/integrity/verify", json={"from_seq": bad}).status_code == 422
    verify.assert_not_awaited()


def test_from_seq_at_its_bounds_is_accepted() -> None:
    with patch("api.audit.verify_now", AsyncMock(return_value=_report())):
        for ok in (1, 2**62):
            assert _client().post("/api/audit/integrity/verify", json={"from_seq": ok}).status_code == 200


@pytest.mark.asyncio
async def test_a_second_verification_while_one_runs_is_refused_and_the_lock_is_released() -> None:
    import api.audit as audit_api

    async with audit_api._verify_in_flight:
        with patch("api.audit.verify_now", AsyncMock()) as verify:
            response = _client().post("/api/audit/integrity/verify")
        verify.assert_not_awaited()
    assert response.status_code == 409
    with patch("api.audit.verify_now", AsyncMock(return_value=_report())):
        assert _client().post("/api/audit/integrity/verify").status_code == 200
    assert not audit_api._verify_in_flight.locked()
