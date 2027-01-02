# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The destination types and syslog transports an administrator can choose from (#24415)."""

from __future__ import annotations


def destination_type_catalogue() -> list:
    """Ref: #1088.

    Returns the static list of supported destination type descriptors.
    """
    return [
        {
            "value": "seq",
            "label": "Seq",
            "description": "Datalust Seq structured logging server",
            "requires": ["url"],
            "optional": ["api_key"],
        },
        {
            "value": "elasticsearch",
            "label": "Elasticsearch",
            "description": "Elasticsearch cluster for log indexing",
            "requires": ["url"],
            "optional": ["username", "password", "index"],
        },
        {
            "value": "loki",
            "label": "Grafana Loki",
            "description": "Grafana Loki for log aggregation",
            "requires": ["url"],
            "optional": ["username", "password"],
        },
        {
            "value": "syslog",
            "label": "Syslog",
            "description": "Standard syslog server (UDP/TCP/TLS)",
            "requires": ["url"],
            "optional": [
                "syslog_protocol",
                "ssl_verify",
                "ssl_ca_cert",
                "ssl_client_cert",
                "ssl_client_key",
            ],
            "protocols": ["udp", "tcp", "tcp_tls"],
        },
        {
            "value": "webhook",
            "label": "Webhook",
            "description": "Custom HTTP webhook endpoint",
            "requires": ["url"],
            "optional": ["api_key"],
        },
        {
            "value": "file",
            "label": "File",
            "description": "Local file logging",
            "requires": ["file_path"],
            "optional": [],
        },
    ]


def syslog_protocol_catalogue() -> list:
    """Ref: #1088.

    Returns the static list of supported syslog protocol descriptors.
    """
    return [
        {"value": "udp", "label": "UDP", "description": "UDP (unreliable, fast)"},
        {"value": "tcp", "label": "TCP", "description": "TCP (reliable)"},
        {
            "value": "tcp_tls",
            "label": "TCP + TLS",
            "description": "TCP with SSL/TLS encryption",
        },
    ]
