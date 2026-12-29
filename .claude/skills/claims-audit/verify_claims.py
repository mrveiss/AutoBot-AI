#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Check the claims in docs/verification-inventory.json against the docs and the code.

The verifiers are text searches, so a result is a hint and not a verdict. This script never changes a claim's status,
notes, evidence or issue link: it corrects the source lines and the summary, and writes everything a person has to
decide to a review file (claims-review.json, not tracked).
"""

import argparse
import json
import logging
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # the verifiers import autobot_shared

from file_issues import load_inventory, save_inventory  # noqa: E402
from verifiers import (  # noqa: E402
    BaseVerifier,
    CodeVerifier,
    ConfigVerifier,
    EndpointVerifier,
    SearchFailed,
    TestVerifier,
    VerificationConfidence,
    VerificationResult,
    VerificationStatus,
)

# Standalone CLI: these lines are its output for the person who runs it, so it sets up plain stdlib logging itself.
logger = logging.getLogger(__name__)

STATUSES = ("wired", "partial", "broken")
#: The generated report repeats every claim, so its lines are not new claims.
REPORT_PATH = "docs/verification.md"

_MARKUP_RE = re.compile(r"[*`]+|(?<!\w)_+|_+(?!\w)")
#: A table cell border or a line break inside a diagram label separates words.
_SEPARATOR_RE = re.compile(r"<br\s*/?>|\|")


def plain(text: str) -> str:
    """Text without Markdown markup and with single spaces, so an excerpt matches the line it came from."""
    return " ".join(_MARKUP_RE.sub("", _SEPARATOR_RE.sub(" ", text)).split())


def mentions(line: str, claim_text: str) -> bool:
    """Whether *line* holds the claim as whole words: "workers: 4" is not in "workers: 40"."""
    return re.search(rf"(?<!\w){re.escape(plain(claim_text))}(?!\w)", plain(line)) is not None


def find_source_line(claim: Dict[str, Any], repo_root: Path) -> Optional[int]:
    """The line that holds the claim now: the recorded one if it still does, else the first; None if it is gone."""
    source = claim["source"]
    path = repo_root / source["file"]
    if not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    found = [number for number, line in enumerate(lines, start=1) if mentions(line, claim["claim"])]
    if source["line"] in found:
        return source["line"]
    return found[0] if found else None


def new_claims(claims: List[Dict[str, Any]], extracted: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Extracted claims that no inventory entry covers. A person decides which of them join the inventory."""
    known: Dict[str, List[str]] = {}
    for claim in claims:
        known.setdefault(claim["source"]["file"], []).append(claim["claim"])
    return [
        item
        for item in extracted
        if item["source"]["file"] != REPORT_PATH
        and not any(mentions(item["claim"], text) for text in known.get(item["source"]["file"], ()))
    ]


def summarize(claims: List[Dict[str, Any]]) -> Dict[str, int]:
    """Counts per status, in the shape generate_report.py reads."""
    counts = Counter(claim["status"] for claim in claims)
    return {"total": len(claims), **{status: counts[status] for status in STATUSES}}


class ClaimsVerifier:
    """Compares each inventory claim with what the verifiers find."""

    def __init__(self, repo_root: str):
        """Initialize with the repository root the searches run in."""
        self.repo_root = repo_root
        self.verifiers: List[BaseVerifier] = [
            EndpointVerifier(repo_root),
            TestVerifier(repo_root),
            ConfigVerifier(repo_root),
            CodeVerifier(repo_root),
        ]

    def verify_claim(self, claim: Dict[str, Any]) -> VerificationResult:
        """The first suitable verifier's result. A search that failed is `manual`, never `broken`."""
        for verifier in self.verifiers:
            if verifier.can_verify(claim):
                try:
                    return verifier.verify(claim)
                except SearchFailed as e:
                    return self._unchecked(f"The search failed, so nothing was checked: {e}")
        return self._unchecked("No automated verifier available")

    @staticmethod
    def _unchecked(reason: str) -> VerificationResult:
        return VerificationResult(VerificationStatus.MANUAL, VerificationConfidence.LOW, notes=reason)

    def review(self, inventory: Dict[str, Any], extracted: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
        """Correct source lines and the summary in *inventory*; return what a person has to look at."""
        claims = inventory["claims"]
        review: Dict[str, List[Dict[str, Any]]] = {"disagreements": [], "not_checked": [], "source_missing": []}
        for claim in claims:
            self._review_claim(claim, review)
        inventory["summary"] = summarize(claims)
        review["candidates"] = new_claims(claims, extracted)
        return review

    def _review_claim(self, claim: Dict[str, Any], review: Dict[str, List[Dict[str, Any]]]) -> None:
        line = find_source_line(claim, Path(self.repo_root))
        if line is None:
            review["source_missing"].append({"id": claim["id"], "claim": claim["claim"], "source": claim["source"]})
        else:
            claim["source"]["line"] = line

        found = self.verify_claim(claim).to_dict()
        entry = {"id": claim["id"], "recorded_status": claim["status"], "found": found}
        if found["status"] == VerificationStatus.MANUAL.value:
            review["not_checked"].append(entry)
        elif found["status"] != claim["status"]:
            review["disagreements"].append(entry)


def load_claims(input_path: str) -> List[Dict[str, Any]]:
    """Load the claims extract_claims.py wrote."""
    with open(input_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and "claims" in data:
        return data["claims"]
    raise ValueError("Invalid claims JSON format")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check the inventory's claims against the docs and the code")
    parser.add_argument("input", help="Extracted claims JSON file (from extract_claims.py)")
    parser.add_argument(
        "-i",
        "--inventory",
        type=Path,
        default=Path("docs/verification-inventory.json"),
        help="Inventory to check; source lines and the summary are updated in place",
    )
    parser.add_argument(
        "--review",
        type=Path,
        default=Path(__file__).parent / "claims-review.json",
        help="Where to write what a person has to decide",
    )
    parser.add_argument("-r", "--repo-root", default=".", help="Repository root directory (default: current directory)")
    return parser.parse_args()


def _log_review(inventory: Dict[str, Any], review: Dict[str, List[Dict[str, Any]]], review_path: Path) -> None:
    logger.info("Claims in the inventory: %d", inventory["summary"]["total"])
    logger.info("  Search disagrees with the recorded status: %d", len(review["disagreements"]))
    logger.info("  Not checked automatically: %d", len(review["not_checked"]))
    logger.info("  Recorded text not found in its source file: %d", len(review["source_missing"]))
    logger.info("Extracted claims not in the inventory: %d", len(review["candidates"]))
    logger.info("No status was changed. Work through %s, then set meta.generated_at in the inventory.", review_path)


def main() -> int:
    """Main entry point."""
    args = _parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    repo_root = Path(args.repo_root).resolve()
    if not repo_root.is_dir():
        logger.error("Error: Repository root not found: %s", repo_root)
        return 1
    try:
        extracted = load_claims(args.input)
        inventory = load_inventory(args.inventory)
    except (OSError, ValueError) as e:
        logger.error("Error loading claims: %s", e)
        return 1

    review = ClaimsVerifier(str(repo_root)).review(inventory, extracted)
    save_inventory(inventory, args.inventory)
    save_inventory(review, args.review)
    _log_review(inventory, review, args.review)
    return 0


if __name__ == "__main__":
    sys.exit(main())
