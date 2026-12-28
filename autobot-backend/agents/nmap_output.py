# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading nmap's plain output, shared by the network agents (#18132)."""

from typing import Any, Dict, List


def parse_open_tcp_ports(output: str) -> List[Dict[str, Any]]:
    """One ``port`` / ``state`` / ``service`` entry per TCP port whose state is exactly ``open``."""
    open_ports = []
    for line in output.split("\n"):
        parts = line.split()
        if len(parts) >= 3 and parts[0].endswith("/tcp") and parts[1] == "open":
            open_ports.append({"port": parts[0].split("/")[0], "state": "open", "service": parts[2]})
    return open_ports
