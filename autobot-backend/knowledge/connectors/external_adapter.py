# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
External Connector Adapter

Issue #8150: Wraps any third-party Python connector package that implements the
subprocess/stdout newline-delimited JSON protocol into an AutoBot AbstractConnector.
One adapter supports the full set of compatible connector packages.

Subprocess protocol
-------------------
Compatible packages accept commands via argv and emit newline-delimited JSON:

    python main.py spec                              -> connector specification
    python main.py check --config cfg.json          -> connection status
    python main.py discover --config cfg.json       -> available streams/catalog
    python main.py read --config cfg.json --catalog cat.json  -> record stream

Message types emitted during ``read``:
    RECORD -- a data record {stream, data: {...}}
    STATE  -- incremental cursor checkpoint
    LOG    -- log line from the connector process
    TRACE  -- error/exception trace

Config keys (inside ``config.config``)
---------------------------------------
    entrypoint:       Path to the connector package's main.py.
    source_config:    Dict of credentials/settings passed as --config JSON.
    selected_streams: List of stream names to ingest (empty = all streams).
    field_map:        Per-stream mapping {field_name: "title"|"body"|"metadata"}.
                      Unmapped fields are serialized as JSON and appended to content.
    state_key:        Redis key for persisting STATE checkpoints.
                      Defaults to ``connector:{connector_id}:external_state``.
"""

import asyncio
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime
from typing import Any, Dict, List, Optional

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.secret_redaction import redact_content, redact_text
from autobot_shared.subprocess_reap import kill_and_reap
from autobot_shared.time_utils import now_utc
from knowledge.connectors.base import AbstractConnector
from knowledge.connectors.models import (
    ChangeInfo,
    ConnectorConfig,
    ContentResult,
    SourceInfo,
    SourceLeftOut,
    SyncResult,
)
from knowledge.connectors.registry import ConnectorRegistry
from knowledge.connectors.secret_values import known_value_mask

logger = get_logger(__name__)

# Message type constants from the subprocess protocol
_MSG_RECORD = "RECORD"
_MSG_STATE = "STATE"
_MSG_LOG = "LOG"
_MSG_TRACE = "TRACE"

# Subprocess timeouts (seconds)
_CHECK_TIMEOUT = 30
_DISCOVER_TIMEOUT = 60


def _write_json(payload: Any) -> str:
    """The path of a new temporary file holding *payload*; the caller removes it (:func:`_remove`)."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(payload, f)
    return f.name


def _remove(paths: List[str]) -> None:
    for path in paths:
        try:
            os.unlink(path)
        except OSError:
            pass


def _read_status(result: SyncResult, exit_code: int) -> str:
    """The status of a read run. A process that ended with an error code and stored nothing failed (#24336)."""
    if not result.errors:
        return "success"
    return "failed" if exit_code and not result.added else "partial"


def _parse_catalog(stdout: bytes) -> Optional[Dict[str, Any]]:
    """Return the first catalog in the discover output, or None.

    A CATALOG message carries it under "catalog"; some connectors emit the
    catalog object directly (a line with "streams").
    """
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("type") == "CATALOG":
            return msg.get("catalog", {})
        if "streams" in msg:
            return msg
    return None


@ConnectorRegistry.register("external_adapter")
class ExternalConnectorAdapter(AbstractConnector):
    """Wraps a third-party connector package using the subprocess/stdout JSON protocol.

    Converts RECORD messages to ContentResult for KB ingestion.
    Persists STATE messages to Redis for incremental sync resumption.
    """

    __plain_config_fields__ = frozenset({"state_key"})  # a Redis key name, not a credential (#22629)

    connector_type = "external_adapter"
    tier = 2  # Requires credentials in source_config

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        cfg = config.config
        self._entrypoint: str = cfg.get("entrypoint", "")
        self._source_config: Dict[str, Any] = cfg.get("source_config", {})
        self._selected_streams: List[str] = cfg.get("selected_streams", [])
        self._field_map: Dict[str, Any] = cfg.get("field_map", {})
        self._state_key: str = cfg.get("state_key", "connector:%s:external_state" % config.connector_id)
        self._mask_known = known_value_mask(cfg)

    def _without_credentials(self, text: str) -> str:
        """*text* with this connector's own values and anything shaped like a credential masked (#24336)."""
        return redact_content(redact_text(self._mask_known(text)))

    # ------------------------------------------------------------------
    # AbstractConnector interface
    # ------------------------------------------------------------------

    async def test_connection(self) -> bool:
        """Run the check command and return True if status is SUCCEEDED."""
        try:
            stdout = await self._run_to_end("check", _CHECK_TIMEOUT)
            for line in (stdout or b"").decode("utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                    if msg.get("type") == "CONNECTION_STATUS":
                        status = (msg.get("connectionStatus") or {}).get("status", "")
                        return status == "SUCCEEDED"
                except json.JSONDecodeError:
                    continue
            return False
        except Exception as exc:
            self.logger.error("test_connection failed: %s", self._without_credentials(str(exc)))
            return False

    async def discover_sources(self) -> List[SourceInfo]:
        """Run the discover command and return one SourceInfo per selected stream."""
        try:
            catalog = _parse_catalog(await self._run_to_end("discover", _DISCOVER_TIMEOUT) or b"")
            if not catalog:
                return []
            return self._catalog_to_sources(catalog)
        except Exception as exc:
            self.logger.error("discover_sources failed: %s", self._without_credentials(str(exc)))
            return []

    async def _run_to_end(self, command: str, timeout: int) -> Optional[bytes]:
        """What *command* (check, discover) wrote; ``None`` when it did not end well.

        A command that takes too long is stopped here and reported as a timeout, never by the code that the
        stop left behind. One that ends by itself with an error code failed, whatever it wrote (#24336).
        """
        config_path = _write_json(self._source_config)
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                self._entrypoint,
                command,
                "--config",
                config_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except asyncio.TimeoutError:
                self.logger.warning("%s command timed out after %ds", command, timeout)
                return None
            finally:
                await kill_and_reap(proc, bounded=True)  # returns at once for a process that has ended
            for line in stderr.decode("utf-8", errors="replace").splitlines():
                if line.strip():
                    self.logger.warning("%s stderr: %s", command, self._without_credentials(line))
            if proc.returncode:
                self.logger.error("%s command ended with exit code %s", command, proc.returncode)
                return None
            return stdout
        finally:
            _remove([config_path])

    def _catalog_to_sources(self, catalog: Dict[str, Any]) -> List[SourceInfo]:
        """Build one SourceInfo per named, selected stream in *catalog*."""
        sources: List[SourceInfo] = []
        for stream_def in catalog.get("streams", []):
            name = stream_def.get("stream", {}).get("name") or stream_def.get("name", "")
            if not name:
                continue
            if self._selected_streams and name not in self._selected_streams:
                continue
            sources.append(
                SourceInfo(
                    source_id="stream:%s" % name,  # the ids hold the stream's own name, or they name no stream
                    name=self._without_credentials(name),  # it goes to the screen
                    path=name,
                    content_type="application/json",
                    size_bytes=0,
                    last_modified=now_utc(),
                    metadata={"stream_name": name},
                )
            )
        return sources

    async def fetch_content(self, source_id: str) -> ContentResult | None:
        """Not meaningful for streaming adapters -- use sync() instead."""
        raise NotImplementedError(
            "ExternalConnectorAdapter uses streaming sync(); "
            "fetch_content() is not supported for this connector type."
        )

    async def detect_changes(self, since: datetime | None = None) -> List[ChangeInfo]:
        """Returns empty list -- sync() drives change detection via STATE cursor."""
        return []

    def _catalog(self, incremental: bool) -> dict:
        """The selected streams, in the form that the read command expects."""
        return {
            "streams": [
                {
                    "stream": {"name": s, "json_schema": {}},
                    "sync_mode": "incremental" if incremental else "full_refresh",
                    "destination_sync_mode": "append",
                }
                for s in self._selected_streams
            ]
        }

    async def sync(self, incremental: bool = True) -> SyncResult:
        """Stream the read command stdout, convert RECORD messages to KB content.

        STATE messages are persisted to Redis for incremental resumption.
        LOG messages are forwarded to the logger.
        TRACE messages that carry an error are captured in the SyncResult.
        """
        started_at = now_utc()
        result = SyncResult(
            connector_id=self.config.connector_id,
            started_at=started_at,
            completed_at=None,
            status="failed",
        )

        written: List[str] = []
        try:
            exit_code = await self._run_read_command(await self._read_command(incremental, written), result)
            result.status = _read_status(result, exit_code)

        except Exception as exc:
            self.logger.error("External adapter sync failed: %s", self._without_credentials(str(exc)))
            result.errors.append("the sync of the external connector failed (%s)" % type(exc).__name__)
            result.status = "failed"
        finally:
            result.completed_at = now_utc()
            _remove(written)

        return result

    async def _read_command(self, incremental: bool, written: List[str]) -> List[str]:
        """The read command with its files; each is named in *written* at once, so that the caller removes it."""

        def _write(payload: Any) -> str:
            written.append(_write_json(payload))
            return written[-1]

        cmd = [sys.executable, self._entrypoint, "read", "--config", _write(self._source_config)]
        cmd.extend(["--catalog", _write(self._catalog(incremental))])
        if incremental:
            state = await self._load_state()
            if state:
                cmd.extend(["--state", _write(state)])
        return cmd

    async def _run_read_command(self, cmd: List[str], result: SyncResult) -> int:
        """Run the connector process to its end, take in every message it writes, and return its exit code.

        A run that is cut off here (cancelled, or output that cannot be read) stops the process itself: that
        stop is not reported as the process's own exit code.
        """
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert proc.stdout is not None
        assert proc.stderr is not None

        stderr_task = asyncio.create_task(self._drain_stderr(proc.stderr))
        try:
            await self._read_messages(proc.stdout, result)
            exit_code = await proc.wait()
            await stderr_task
        finally:
            await kill_and_reap(proc, bounded=True)  # returns at once for a process that has ended
            stderr_task.cancel()
        if exit_code:  # it stopped before the end of its stream (#24245)
            result.errors.append("the connector process ended with exit code %s" % exit_code)
        return exit_code

    # ------------------------------------------------------------------
    # Message handlers
    # ------------------------------------------------------------------

    async def _read_messages(self, stdout, result: SyncResult) -> None:
        """Hand every message on *stdout*, one JSON object per line, to its handler."""
        async for line in stdout:
            line_str = line.decode("utf-8", errors="replace").strip()
            if not line_str:
                continue
            try:
                msg = json.loads(line_str)
            except json.JSONDecodeError:
                self.logger.debug("Non-JSON stdout line: %s", self._without_credentials(line_str)[:200])
                continue

            msg_type = msg.get("type", "")
            if msg_type == _MSG_RECORD:
                await self._handle_record(msg, result)
            elif msg_type == _MSG_STATE:
                await self._handle_state(msg, result)
            elif msg_type == _MSG_LOG:
                self._handle_log(msg)
            elif msg_type == _MSG_TRACE:
                self._handle_trace(msg, result)

    async def _handle_record(self, msg: Dict[str, Any], result: SyncResult) -> None:
        """Convert a RECORD message to ContentResult and ingest into KB."""
        stream_name = msg.get("stream", "")
        shown = self._without_credentials(str(stream_name))
        data = msg.get("record", {}).get("data", msg.get("data", {}))
        if not data:
            return
        content = self._convert_record(stream_name, data)
        if content is None:
            return
        try:
            await self._ingest_content(content)
            result.added += 1
        except SourceLeftOut as left_out:
            self.logger.warning(
                "A record of stream %s is left out: %s", shown, self._without_credentials(str(left_out))
            )
            result.sources_left_out += 1
        except Exception as exc:
            self.logger.error("Record ingestion failed for stream %s: %s", shown, self._without_credentials(str(exc)))
            result.errors.append("stream=%s: not stored (%s)" % (shown, type(exc).__name__))

    async def _handle_state(self, msg: Dict[str, Any], result: SyncResult) -> None:
        """Persist STATE cursor to Redis for incremental resumption.

        Not after an error: the cursor would then lie behind a record that is not stored, and no later run
        would read that one again (#24189).
        """
        if result.errors:
            return
        state_data = msg.get("state", {}).get("data", msg.get("data", {}))
        if state_data:
            await self._save_state(state_data)
            self.logger.debug("Persisted STATE checkpoint for connector %s", self.config.connector_id)

    def _handle_log(self, msg: Dict[str, Any]) -> None:
        """Forward LOG message from subprocess to logger."""
        level = msg.get("log", {}).get("level", "INFO").upper()
        text = self._without_credentials(str(msg.get("log", {}).get("message", msg)))
        if level in ("ERROR", "FATAL"):
            self.logger.error("connector log: %s", text)
        elif level == "WARN":
            self.logger.warning("connector log: %s", text)
        else:
            self.logger.info("connector log: %s", text)

    def _handle_trace(self, msg: Dict[str, Any], result: SyncResult) -> None:
        """Capture a TRACE error message into the SyncResult. Any other trace (a status, an estimate) is no error."""
        trace = msg.get("trace", {})
        error = trace.get("error") or {}
        if not error and trace.get("type", "ERROR") != "ERROR":
            self.logger.debug("connector trace: %s", self._without_credentials(str(msg)))
            return
        message = self._without_credentials(str(error.get("message") or msg))
        self.logger.error("connector trace: %s", message)
        result.errors.append("TRACE: %s" % message)

    async def _drain_stderr(self, stderr) -> None:
        """Read and log subprocess stderr at WARNING level."""
        async for line in stderr:
            text = line.decode("utf-8", errors="replace").strip()
            if text:
                self.logger.warning("connector stderr: %s", self._without_credentials(text))

    # ------------------------------------------------------------------
    # Record conversion
    # ------------------------------------------------------------------

    def _convert_record(self, stream_name: str, data: Dict[str, Any]) -> ContentResult | None:
        """Map record fields to ContentResult using field_map config.

        Fields mapped to "title" and "body" are joined as content.
        Fields mapped to "metadata" (list) are stored in metadata dict.
        Unmapped fields are serialized as JSON and appended to content.
        """
        stream_map = self._field_map.get(stream_name, self._field_map)

        title_field = stream_map.get("title", "")
        body_field = stream_map.get("body", "")
        metadata_fields = stream_map.get("metadata", [])
        if isinstance(metadata_fields, str):
            metadata_fields = [metadata_fields]

        title = str(data.get(title_field, "")) if title_field else ""
        body = str(data.get(body_field, "")) if body_field else ""

        mapped_keys = {title_field, body_field} | set(metadata_fields)
        unmapped = {k: v for k, v in data.items() if k not in mapped_keys and k}

        parts = []
        if title:
            parts.append(title)
        if body:
            parts.append(body)
        if unmapped:
            parts.append(json.dumps(unmapped, ensure_ascii=False))

        content_text = "\n\n".join(parts)
        if not content_text.strip():
            return None

        metadata: Dict[str, Any] = {
            "stream_name": stream_name,
            "connector_id": self.config.connector_id,
        }
        for field_name in metadata_fields:
            if field_name in data:
                metadata[field_name] = data[field_name]

        source_id = "ext:%s:%s" % (
            stream_name,
            hashlib.md5(content_text.encode("utf-8"), usedforsecurity=False).hexdigest()[:12],
        )

        return ContentResult(
            source_id=source_id,
            content=content_text,
            content_type="application/json",
            metadata=metadata,
        )

    # ------------------------------------------------------------------
    # State persistence (incremental sync)
    # ------------------------------------------------------------------

    async def _load_state(self) -> Optional[Dict[str, Any]]:
        """Load the last STATE checkpoint from Redis."""
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client()
            if redis is None:
                return None
            raw = await redis.get(self._state_key)
            if raw is None:
                return None
            return json.loads(decode_redis_value(raw))
        except Exception as exc:
            self.logger.warning("Failed to load external state: %s", self._without_credentials(str(exc)))
            return None

    async def _save_state(self, state: Dict[str, Any]) -> None:
        """Persist STATE checkpoint to Redis."""
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client()
            if redis is None:
                return
            await redis.set(self._state_key, json.dumps(state, ensure_ascii=False))
        except Exception as exc:
            self.logger.warning("Failed to save external state: %s", self._without_credentials(str(exc)))
