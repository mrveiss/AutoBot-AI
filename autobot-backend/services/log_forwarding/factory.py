# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The destination object for a configuration, and what makes a configuration refused (#24415)."""

from __future__ import annotations

from typing import Optional

from services.log_forwarding.base import DeliveryError, LogDestination
from services.log_forwarding.destination_config import DestinationConfig, DestinationType
from services.log_forwarding.http_destinations import (
    ElasticsearchDestination,
    LokiDestination,
    SeqDestination,
    WebhookDestination,
)
from services.log_forwarding.socket_destinations import FileLogDestination, SyslogDestination, forwarded_file_path

_DESTINATIONS = {
    DestinationType.SEQ: SeqDestination,
    DestinationType.ELASTICSEARCH: ElasticsearchDestination,
    DestinationType.LOKI: LokiDestination,
    DestinationType.WEBHOOK: WebhookDestination,
    DestinationType.FILE: FileLogDestination,
    DestinationType.SYSLOG: SyslogDestination,
}


def create_destination(config: DestinationConfig) -> LogDestination:
    """Factory function to create destination instance."""
    return _DESTINATIONS[config.type](config)


def destination_refusal(config: DestinationConfig) -> Optional[str]:
    """Why ``config`` must not be saved, in words safe to answer with; None when it may. Reads the disk.

    A disabled destination is not refused, so an old one with a path no longer allowed can be switched off.
    """
    if config.enabled and config.type == DestinationType.FILE and config.file_path:
        try:
            forwarded_file_path(config.file_path)
        except DeliveryError as exc:
            return str(exc)
    return None
