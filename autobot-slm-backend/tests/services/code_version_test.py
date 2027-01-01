# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for code version tracking (Issue #741).

The slm-backend root conftest stubs ``sqlalchemy`` / ``models.database`` /
``models.schemas`` as MagicMocks for api/* tests, so a bare import here would
assert against inert mock chains instead of the real ORM/schema contracts
(#11737).  Following the established real-load pattern
(tests/services/test_node_ansible_target_11717.py, #11224/#11478), this module
swaps in the REAL sqlalchemy + models modules at import time, binds what it
needs, then restores the stubs so sibling test files are unaffected.  The
swap is re-activated around runtime work (in-memory engine creation,
``api.nodes`` import) via ``real_modules_swapped`` — SQLAlchemy lazy-loads
dialect machinery through ``sys.modules`` at ``create_engine()`` time, which
would otherwise resolve into the restored MagicMock stubs.
"""

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from _code_sync_import import import_code_sync  # noqa: E402
from _real_orm_import import build_real_modules, real_modules_swapped  # noqa: E402

from testkit.fake_async_session import FakeAsyncSession  # noqa: E402

_REAL_MODULES = build_real_modules(("models.database", "models.schemas", "services.code_status"))
_real_md = _REAL_MODULES["models.database"]
_real_ms = _REAL_MODULES["models.schemas"]

Base = _real_md.Base
CodeStatus = _real_md.CodeStatus
Node = _real_md.Node
HeartbeatRequest = _real_ms.HeartbeatRequest
HeartbeatResponse = _real_ms.HeartbeatResponse

with real_modules_swapped(_REAL_MODULES):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker


@pytest.fixture(scope="function")
def slm_db_session():
    """Create an in-memory SQLite database for SLM models."""
    with real_modules_swapped(_REAL_MODULES):
        engine = create_engine(  # canonical: ignore py-adhoc-db-engine (test-local engine)
            "sqlite:///:memory:", echo=False
        )  # canonical: ignore py-adhoc-db-engine (test-local engine)
        Base.metadata.create_all(engine)
        SessionLocal = sessionmaker(bind=engine)  # canonical: ignore py-adhoc-db-engine (test-local session factory)
        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()


class TestNodeCodeVersion:
    """Test Node code version fields."""

    def test_node_has_code_version_field(self, slm_db_session):
        """Node model should have code_version field."""
        node = Node(
            node_id="test-node-1",
            hostname="test-host",
            ip_address="192.168.1.1",
            code_version="abc123def",
        )
        slm_db_session.add(node)
        slm_db_session.commit()

        saved = slm_db_session.query(Node).filter(Node.node_id == "test-node-1").first()
        assert saved is not None
        assert saved.code_version == "abc123def"

    def test_node_has_code_status_field(self, slm_db_session):
        """Node model should have code_status field."""
        node = Node(
            node_id="test-node-2",
            hostname="test-host",
            ip_address="192.168.1.2",
            code_status=CodeStatus.UNKNOWN.value,
        )
        slm_db_session.add(node)
        slm_db_session.commit()

        saved = slm_db_session.query(Node).filter(Node.node_id == "test-node-2").first()
        assert saved is not None
        assert saved.code_status == "unknown"

    def test_code_version_defaults_to_none(self, slm_db_session):
        """code_version should default to None (nullable)."""
        node = Node(
            node_id="test-node-3",
            hostname="test-host",
            ip_address="192.168.1.3",
        )
        slm_db_session.add(node)
        slm_db_session.commit()

        saved = slm_db_session.query(Node).filter(Node.node_id == "test-node-3").first()
        assert saved is not None
        assert saved.code_version is None

    def test_code_status_defaults_to_unknown(self, slm_db_session):
        """code_status should default to 'unknown'."""
        node = Node(
            node_id="test-node-4",
            hostname="test-host",
            ip_address="192.168.1.4",
        )
        slm_db_session.add(node)
        slm_db_session.commit()

        saved = slm_db_session.query(Node).filter(Node.node_id == "test-node-4").first()
        assert saved is not None
        assert saved.code_status == CodeStatus.UNKNOWN.value

    def test_code_status_enum_values(self):
        """CodeStatus enum should have required values."""
        assert CodeStatus.UP_TO_DATE.value == "up_to_date"
        assert CodeStatus.OUTDATED.value == "outdated"
        assert CodeStatus.UNKNOWN.value == "unknown"

    def test_code_status_can_be_updated(self, slm_db_session):
        """code_status should be updatable."""
        node = Node(
            node_id="test-node-5",
            hostname="test-host",
            ip_address="192.168.1.5",
            code_status=CodeStatus.UNKNOWN.value,
        )
        slm_db_session.add(node)
        slm_db_session.commit()

        # Update the status
        node.code_status = CodeStatus.UP_TO_DATE.value
        node.code_version = "abc123"
        slm_db_session.commit()

        saved = slm_db_session.query(Node).filter(Node.node_id == "test-node-5").first()
        assert saved.code_status == "up_to_date"
        assert saved.code_version == "abc123"


class TestHeartbeatSchemas:
    """Test heartbeat schema extensions (Issue #741)."""

    def test_heartbeat_request_accepts_code_version(self):
        """HeartbeatRequest should accept code_version field."""
        request = HeartbeatRequest(
            cpu_percent=25.0,
            memory_percent=50.0,
            disk_percent=30.0,
            code_version="abc123def456",
        )
        assert request.code_version == "abc123def456"

    def test_heartbeat_request_code_version_optional(self):
        """HeartbeatRequest code_version should be optional."""
        request = HeartbeatRequest(
            cpu_percent=10.0,
            memory_percent=20.0,
            disk_percent=15.0,
        )
        assert request.code_version is None

    def test_heartbeat_response_includes_update_info(self):
        """HeartbeatResponse should include update availability info."""
        response = HeartbeatResponse(
            status="ok",
            update_available=True,
            latest_version="def789abc",
        )
        assert response.update_available is True
        assert response.latest_version == "def789abc"

    def test_heartbeat_response_defaults(self):
        """HeartbeatResponse should have sensible defaults."""
        response = HeartbeatResponse()
        assert response.status == "ok"
        assert response.update_available is False
        assert response.latest_version is None
        assert response.update_url is None

    def test_heartbeat_response_with_update_url(self):
        """HeartbeatResponse should support update_url field."""
        response = HeartbeatResponse(
            status="ok",
            update_available=True,
            latest_version="v1.2.3",
            update_url="https://github.com/mrveiss/AutoBot-AI/releases/tag/v1.2.3",
        )
        assert response.update_url == "https://github.com/mrveiss/AutoBot-AI/releases/tag/v1.2.3"


@pytest.fixture(scope="module")
def nodes_module():
    """The real ``api.nodes``, bound to the real models, without leaving it in ``sys.modules``."""
    previous = sys.modules.get("api.nodes")
    with real_modules_swapped(_REAL_MODULES):
        sys.modules.pop("api.nodes", None)
        sys.modules.pop("services.node_events", None)
        try:
            return importlib.import_module("api.nodes")
        finally:
            sys.modules.pop("services.node_events", None)  # do not leak real-model binding (#17856)
            if previous is not None:
                sys.modules["api.nodes"] = previous
            else:
                sys.modules.pop("api.nodes", None)


def _heartbeat(nodes, code_version: str | None, latest_version: str) -> tuple[SimpleNamespace, dict]:
    """POST one heartbeat to the real route; return the node row it stamped and the answer."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    node = SimpleNamespace(node_id="test-node", ansible_name="test-node", code_version=code_version, code_status=None)
    setting = SimpleNamespace(value=latest_version)
    session = FakeAsyncSession(default_result=[setting], rows={"node": node})
    app = FastAPI()
    app.include_router(nodes.router, prefix="/api")
    app.dependency_overrides[nodes.get_db] = lambda: session
    reconciler = SimpleNamespace(update_node_heartbeat=AsyncMock(return_value=node))
    with (
        patch.object(nodes, "reconciler_service", reconciler),
        patch.object(nodes, "acknowledged_inventory_hash", AsyncMock(return_value=None)),
    ):
        response = TestClient(app).post(
            "/api/nodes/test-node/heartbeat",
            json={"cpu_percent": 1.0, "memory_percent": 1.0, "disk_percent": 1.0},
        )
    assert response.status_code == 200, response.text
    return node, response.json()


def _package_download_path(node_id: str) -> str:
    """The path the real code-sync router serves a node's package on, mounted as ``main.py`` mounts it."""
    from fastapi import FastAPI

    main = (Path(__file__).resolve().parents[2] / "main.py").read_text(encoding="utf-8")
    assert 'include_router(code_sync_router, prefix="/api",' in main
    app = FastAPI()
    app.include_router(import_code_sync().router, prefix="/api")
    return app.url_path_for("get_code_package", node_id=node_id)


class TestHeartbeatVersionTracking:
    """Tests for heartbeat version tracking (Issue #741)."""

    def test_version_comparison_logic_up_to_date(self, nodes_module):
        """The route marks a node UP_TO_DATE when versions match."""
        node, _ = _heartbeat(nodes_module, "abc123", "abc123")
        assert node.code_status == CodeStatus.UP_TO_DATE.value

    def test_version_comparison_logic_outdated(self, nodes_module):
        """The route marks a node OUTDATED when versions differ."""
        node, _ = _heartbeat(nodes_module, "abc123", "def456")
        assert node.code_status == CodeStatus.OUTDATED.value

    def test_version_comparison_logic_unknown_no_version(self, nodes_module):
        """The route marks a node UNKNOWN when it has no recorded version."""
        node, _ = _heartbeat(nodes_module, None, "def456")
        assert node.code_status == CodeStatus.UNKNOWN.value

    def test_heartbeat_response_update_available_true(self, nodes_module):
        """An outdated node is told an update is available."""
        _, answer = _heartbeat(nodes_module, "abc123", "def456")

        assert answer["update_available"] is True
        assert answer["latest_version"] == "def456"
        assert answer["update_url"] == _package_download_path("test-node")

    def test_heartbeat_response_update_available_false(self, nodes_module):
        """An up-to-date node is told nothing."""
        _, answer = _heartbeat(nodes_module, "abc123", "abc123")

        assert answer["update_available"] is False
        assert answer["latest_version"] is None
        assert answer["update_url"] is None


class TestHasFailedAutobotService:
    """Unit tests for _has_failed_autobot_service (Issue #1709).

    Verifies the function checks monitored services only (extra_data["services"]),
    not discovered_services, so failed non-monitored autobot-* units (e.g. autobot-vnc
    on a headless browser node) do not cause false code_current_service_failed reports.
    """

    @staticmethod
    def _call(extra_data):
        """Import and call the function under test.

        api/nodes.py imports sqlalchemy.exc and models.schemas at module
        scope; import it inside the real-module swap so those resolve to the
        real packages instead of the root-conftest MagicMock stubs (#11737).
        """
        with real_modules_swapped(_REAL_MODULES):
            try:
                module = importlib.import_module("api.nodes")
            finally:
                sys.modules.pop("services.node_events", None)  # do not leak real-model binding (#17856)
        return module._has_failed_autobot_service(extra_data)

    def test_returns_false_when_extra_data_is_none(self):
        """None extra_data must not raise and must return False."""
        assert self._call(None) is False

    def test_returns_false_when_no_services_key(self):
        """Missing services dict returns False (nothing monitored)."""
        assert self._call({"discovered_services": []}) is False

    def test_returns_false_when_monitored_services_empty(self):
        """Empty services dict returns False."""
        assert self._call({"services": {}}) is False

    def test_returns_false_when_monitored_autobot_service_is_active(self):
        """autobot-playwright running → no failure."""
        extra_data = {
            "services": {
                "autobot-playwright": {"active": True, "status": "active"},
                "nginx": {"active": True, "status": "active"},
            }
        }
        assert self._call(extra_data) is False

    def test_returns_true_when_monitored_autobot_service_is_failed(self):
        """autobot-playwright failed in monitored list → failure detected."""
        extra_data = {
            "services": {
                "autobot-playwright": {"active": False, "status": "failed"},
            }
        }
        assert self._call(extra_data) is True

    def test_returns_false_for_failed_non_monitored_autobot_vnc(self):
        """Issue #1709: autobot-vnc failed in discovered_services but NOT monitored.

        Browser node .25 runs autobot-playwright (monitored) but may have
        autobot-vnc registered as a systemd unit in failed state when VNC is not
        in use. The old code scanned discovered_services and flagged this as a
        failure. The new code only checks extra_data["services"].
        """
        extra_data = {
            # Monitored services (slm_services_to_monitor): playwright is healthy.
            "services": {
                "autobot-playwright": {"active": True, "status": "active"},
                "nginx": {"active": True, "status": "active"},
            },
            # discovered_services: includes a failed autobot-vnc unit.
            "discovered_services": [
                {"name": "autobot-playwright", "status": "running"},
                {"name": "autobot-vnc", "status": "failed"},
                {"name": "nginx", "status": "running"},
            ],
        }
        assert self._call(extra_data) is False

    def test_returns_false_for_non_autobot_failed_service_in_monitored(self):
        """A failed non-autobot monitored service (e.g. nginx) is not flagged."""
        extra_data = {
            "services": {
                "autobot-playwright": {"active": True, "status": "active"},
                "nginx": {"active": False, "status": "failed"},
            }
        }
        assert self._call(extra_data) is False

    def test_handles_malformed_service_info_gracefully(self):
        """Non-dict service info in the monitored map must not raise."""
        extra_data = {
            "services": {
                "autobot-playwright": None,
            }
        }
        assert self._call(extra_data) is False
