# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A file that holds a private key is not taken into the knowledge base, whatever its name is (#24146)."""

import base64
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from knowledge.connectors.file_server import FileServerConnector
from knowledge.connectors.models import ConnectorConfig

_KEY = ec.generate_private_key(ec.SECP256R1())
_PEM = _KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _b64(number: int) -> str:
    return base64.urlsafe_b64encode(number.to_bytes(32, "big")).decode().rstrip("=")


_POINT = _KEY.public_key().public_numbers()
_PUBLIC_JWK = {"kty": "EC", "crv": "P-256", "x": _b64(_POINT.x), "y": _b64(_POINT.y)}
_PRIVATE_JWK = {"d": _b64(_KEY.private_numbers().private_value), **_PUBLIC_JWK}
_LEFT_OUT = {
    "minutes.txt": _PEM,
    "long-minutes.md": b"notes\n" * 20_000 + _PEM,
    "signing.json": json.dumps({"keys": [_PUBLIC_JWK, _PRIVATE_JWK]}, indent=1).encode(),
    "export.json": b"\xfe\xed\xfe\xed\x00\x00\x00\x02\x00\x00\x00\x01",
}
_TAKEN_IN = {
    "handbook.txt": _KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ),
    "chain.txt": b"-----BEGIN CERTIFICATE-----\n" + base64.b64encode(b"\x30" * 48) + b"\n",
    "public.json": json.dumps({"keys": [_PUBLIC_JWK], "other": {"d": "a" * 60}}).encode(),
    "notes.md": b"How to make a key.\r\nSecond line.\n",
}


@pytest.fixture
def connector(tmp_path: Path, monkeypatch) -> FileServerConnector:
    """A connector on *tmp_path*; what it takes in lands in ``connector.taken`` by file name."""
    made = FileServerConnector(
        ConnectorConfig(connector_id="fs", connector_type="file_server", name="fs", config={"base_path": str(tmp_path)})
    )
    made.taken = {}

    async def _take(content) -> None:
        made.taken[content.metadata["name"]] = content.content

    monkeypatch.setattr(made, "_ingest_content", _take)
    for name in ("_write_progress", "_write_checkpoint", "_clear_checkpoint"):
        monkeypatch.setattr(made, name, AsyncMock())
    monkeypatch.setattr(made, "_read_checkpoint", AsyncMock(return_value=set()))
    return made


def _write(base: Path, files: dict[str, bytes]) -> None:
    for name, content in files.items():
        (base / name).write_bytes(content)


async def test_keys_are_left_out_and_the_rest_is_taken_in(connector, tmp_path: Path) -> None:
    _write(tmp_path, _LEFT_OUT | _TAKEN_IN)
    (tmp_path / "link.txt").symlink_to(tmp_path / "minutes.txt")

    result = await connector.sync(incremental=False)

    assert set(connector.taken) == set(_TAKEN_IN)
    assert connector.taken["notes.md"] == "How to make a key.\nSecond line.\n"
    assert (result.sources_total, result.sources_done) == (9, 9)
    assert (result.added + result.updated, result.sources_left_out, result.sources_failed) == (4, 5, 0)


async def test_a_link_is_judged_by_its_target_too(connector, tmp_path: Path, tmp_path_factory) -> None:
    beside = tmp_path_factory.mktemp("elsewhere") / "build"
    for folder in (tmp_path / "build", beside):
        folder.mkdir()
    targets = {
        "named.txt": tmp_path / "db_password.txt",
        "skipped.txt": tmp_path / "build" / "notes.txt",
        "outside.txt": beside / "db_password.txt",
        "plain.txt": tmp_path / "handbook.txt",
        "shared.txt": beside / "notes.txt",  # the skipped folders are those below the base
    }
    for name, target in targets.items():
        _write(target.parent, {target.name: b"text"})
        (tmp_path / name).symlink_to(target)
    (tmp_path / "gone.txt").symlink_to(tmp_path / "nowhere.txt")

    await connector.sync(incremental=False)

    assert set(connector.taken) == {"handbook.txt", "plain.txt", "shared.txt"}


async def test_a_run_that_left_something_out_is_a_success(connector, tmp_path: Path, monkeypatch) -> None:
    """Else the next run would read everything again, each time: only a success moves the point it starts from."""
    _write(tmp_path, {"minutes.txt": _PEM})
    warned: list[str] = []
    monkeypatch.setattr(connector.logger, "warning", lambda line, *values: warned.append(line % values))

    result = await connector.sync(incremental=False)

    assert (result.status, result.errors) == ("success", [])
    assert len(warned) == 1 and "minutes.txt holds a private key" in warned[0]
    assert "PRIVATE" not in warned[0], "the content stays out of the log"
