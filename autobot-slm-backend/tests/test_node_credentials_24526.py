# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""RDP and VNC node credentials are one service with the kind as a parameter (#24526)."""

import importlib.util
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession


def _real_node_credentials():
    """The real module by path: conftest.py stubs ``services.node_credentials`` as a MagicMock."""
    path = Path(__file__).resolve().parents[1] / "services" / "node_credentials.py"
    spec = importlib.util.spec_from_file_location("_node_credentials_real_24526", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


real = _real_node_credentials()


def _db(found) -> MagicMock:
    db = MagicMock(spec=AsyncSession)
    result = MagicMock()
    result.scalar_one_or_none.return_value = found
    db.execute.return_value = result
    return db


@contextmanager
def _stand_ins():
    with (
        patch.object(real, "select"),
        patch.object(real, "NodeCredential") as row,
        patch.object(real, "encrypt_data", side_effect=lambda value: f"sealed:{value}"),
        patch.object(real, "settings", SimpleNamespace(vnc_default_port=6080, vnc_default_display=1)),
        patch.object(real, "invalidate_internal_origin_cache") as invalidate,
    ):
        yield row, invalidate


def _new(**fields) -> SimpleNamespace:
    return SimpleNamespace(name="desk", **fields)


async def test_each_kind_stores_its_columns():
    rdp = _new(password=None, port=3389, auth_method="pam", extra_data={})
    vnc = _new(password="pw", port=None, display_number=None, vnc_port=None, vnc_type="desktop")
    vnc.websockify_enabled, vnc.extra_data = True, None
    with _stand_ins() as (row, _):
        await real.rdp_credential_service.create_credential(_db(object()), "n1", rdp)
        await real.vnc_credential_service.create_credential(_db(object()), "n1", vnc)

    stored_rdp, stored_vnc = [dict(call.kwargs, credential_id="x") for call in row.call_args_list]
    common = {"credential_id": "x", "node_id": "n1", "name": "desk", "is_active": True}
    assert stored_rdp == common | {
        "credential_type": "rdp",
        "encrypted_password": None,
        "encrypted_data": None,
        "port": 3389,
        "vnc_type": "pam",
        "websockify_enabled": False,
    }
    assert stored_vnc == common | {
        "credential_type": "vnc",
        "encrypted_password": "sealed:pw",  # pragma: allowlist secret
        "encrypted_data": None,
        "port": 6080,
        "vnc_type": "desktop",
        "display_number": 1,
        "vnc_port": 5901,
        "websockify_enabled": True,
    }


@pytest.mark.parametrize(("service", "dropped"), [("rdp_credential_service", 0), ("vnc_credential_service", 1)])
async def test_only_a_vnc_write_drops_the_cached_origins(service, dropped):
    credential = MagicMock()
    with _stand_ins() as (_, invalidate):
        assert await getattr(real, service).delete_credential(_db(credential), "c1") is True

    assert invalidate.call_count == dropped


@pytest.mark.parametrize("service", ["rdp_credential_service", "vnc_credential_service"])
async def test_a_missing_credential_is_neither_updated_nor_deleted(service):
    db = _db(None)
    with _stand_ins() as (_, invalidate):
        assert await getattr(real, service).update_credential(db, "c1", MagicMock()) is None
        assert await getattr(real, service).delete_credential(db, "c1") is False

    db.commit.assert_not_awaited()
    invalidate.assert_not_called()


_EXTRA = {"gateway_key": "plain-value"}


def _write(**fields) -> SimpleNamespace:
    """A create or update body of either kind: every column field, unset unless given."""
    unset = dict.fromkeys(
        ("name", "password", "port", "auth_method", "is_active", "display_number", "vnc_port", "websockify_enabled"),
    )
    return SimpleNamespace(**unset | {"vnc_type": "desktop", "extra_data": None} | fields)


@pytest.mark.parametrize("service", ["rdp_credential_service", "vnc_credential_service"])
async def test_extra_data_is_stored_encrypted_on_create_and_update(service):
    credential = MagicMock()
    with _stand_ins() as (row, _):
        created = _write(password="pw", extra_data=_EXTRA)  # pragma: allowlist secret
        await getattr(real, service).create_credential(_db(object()), "n1", created)
        await getattr(real, service).update_credential(_db(credential), "c1", _write(extra_data=_EXTRA))

    assert row.call_args.kwargs["encrypted_data"] == f"sealed:{_EXTRA}"
    assert credential.encrypted_data == f"sealed:{_EXTRA}"


@pytest.mark.parametrize("service", ["rdp_credential_service", "vnc_credential_service"])
async def test_an_update_without_extra_data_keeps_the_stored_value(service):
    credential = SimpleNamespace(encrypted_data="sealed:before")
    with _stand_ins():
        await getattr(real, service).update_credential(_db(credential), "c1", _write(name="new name"))

    assert credential.encrypted_data == "sealed:before"


@pytest.mark.parametrize(
    ("service", "schema"),
    [("rdp_credential_service", "RDPCredentialResponse"), ("vnc_credential_service", "VNCCredentialResponse")],
)
def test_no_response_carries_the_stored_extra_data(service, schema):
    # models.schemas is stubbed here, so what the service hands the schema is what is checked.
    credential = MagicMock(encrypted_data="sealed:blob")
    with patch.object(real, schema) as response:
        getattr(real, service).to_response(credential)

    assert not {"extra_data", "encrypted_data"} & set(response.call_args.kwargs)
    assert "sealed:blob" not in response.call_args.kwargs.values()
