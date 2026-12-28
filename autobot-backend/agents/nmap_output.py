# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading nmap's plain output, shared by the network agents (#18132)."""

from typing import Any, Dict, List


def parse_open_tcp_ports(output: str) -> List[Dict[str, Any]]:
    """One ``port`` / ``state`` / ``service`` entry per open TCP port line."""
    open_ports = []
    for line in output.split("\n"):
        if "open" in line and "/tcp" in line:
            parts = line.split()
            if len(parts) >= 3:
                open_ports.append({"port": parts[0].split("/")[0], "state": "open", "service": parts[2]})
    return open_ports
