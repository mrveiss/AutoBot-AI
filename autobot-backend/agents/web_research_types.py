# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response models and tool reference data of ``agents/web_researcher.py`` (#19225)."""

from typing import Any, Dict, List

from pydantic import BaseModel

from web_search_schema import WEB_SEARCH_MAX_RESULTS


class WebResearchRequest(BaseModel):
    query: str
    focus: str = "general"
    max_results: int = WEB_SEARCH_MAX_RESULTS
    include_installation: bool = False


class WebSearchHit(BaseModel):
    title: str
    url: str
    content: str
    relevance_score: float
    source_type: str  # "documentation", "tutorial", "forum", "official"


class WebResearchResponse(BaseModel):
    success: bool
    query: str
    results: List[WebSearchHit]
    summary: str
    execution_time: float
    sources_count: int


# ---------------------------------------------------------------------------
# Tool reference data (from research_agent.py)
# ---------------------------------------------------------------------------

_TOOL_REFERENCE_DATA: Dict[str, Dict[str, Any]] = {
    "nmap": {
        "installation": "sudo apt-get install nmap",
        "usage": "nmap -sS -O target_ip",
        "verification": "nmap --version",
        "prerequisites": ["sudo privileges", "network access"],
    },
    "masscan": {
        "installation": "sudo apt-get install masscan",
        "usage": "masscan -p1-65535 <target_network> --rate=1000",
        "verification": "masscan --version",
        "prerequisites": [
            "sudo privileges",
            "build-essential (if compiling from source)",
        ],
    },
    "zmap": {
        "installation": "sudo apt-get install zmap",
        "usage": "zmap -p 443 -o results.txt",
        "verification": "zmap --version",
        "prerequisites": [
            "sudo privileges",
            "libgmp3-dev libpcap-dev",
        ],
    },
}
