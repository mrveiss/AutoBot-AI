#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
File discovery issues for broken claims found during verification.

Usage:
    python file_issues.py --repo OWNER/NAME [--inventory-path PATH] [--dry-run]

Options:
    --repo OWNER/NAME       The repository whose files change when the claim is fixed: the issues go there, and
                            so does the search for duplicates (#16153)
    --inventory-path PATH   Path to verification-inventory.json (default: docs/verification-inventory.json)
    --dry-run              Print what would be filed without actually creating issues
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional


def load_inventory(inventory_path: Path) -> Dict:
    """Load verification inventory from JSON file."""
    if not inventory_path.exists():
        raise FileNotFoundError(f"Inventory not found: {inventory_path}")

    with open(inventory_path, encoding="utf-8") as f:
        return json.load(f)


def save_inventory(inventory: Dict, inventory_path: Path) -> None:
    """Save updated inventory to JSON file."""
    with open(inventory_path, "w", encoding="utf-8") as f:
        json.dump(inventory, f, indent=2, ensure_ascii=False)
        f.write("\n")  # trailing newline


class DuplicateSearchFailed(RuntimeError):
    """The search for an existing issue gave no answer, so nobody knows whether there is one."""


#: How many issues one duplicate search reads. A full page means there may be more, so it counts as a failed search.
_SEARCH_LIMIT = 500


def issue_title(claim_text: str) -> str:
    """The title of the issue for a claim. The duplicate check compares whole titles, so both use this."""
    title_claim = claim_text[:80] + "..." if len(claim_text) > 80 else claim_text
    return f"discovery(docs): {title_claim} not verified"


def check_duplicate_issue(title: str, repo: str) -> Optional[str]:
    """
    Find the issue this script filed earlier under *title* in *repo*, open or closed.

    Returns the issue URL if found, None if there is none. Raises DuplicateSearchFailed when the search failed.
    """
    argv = ["gh", "issue", "list", "--repo", repo, "--state", "all"]
    argv += ["--search", '"discovery(docs)" "not verified" in:title', "--json", "url,title"]
    argv += ["--limit", str(_SEARCH_LIMIT)]
    try:
        result = subprocess.run(argv, capture_output=True, text=True, check=True)
        issues = json.loads(result.stdout)
        found = next((issue["url"] for issue in issues if issue["title"] == title), None)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError) as e:
        raise DuplicateSearchFailed(str(e)) from e
    if found is None and len(issues) >= _SEARCH_LIMIT:
        raise DuplicateSearchFailed(f"more than {_SEARCH_LIMIT} issues to compare with")
    return found


def create_issue_body(claim_data: Dict) -> str:
    """Generate the issue body for a broken claim."""
    capability = claim_data["capability"]
    source = claim_data["source"]
    notes = claim_data.get("notes", "No additional notes.")
    evidence = claim_data.get("evidence", [])

    # Build evidence section
    evidence_lines = []
    if evidence:
        evidence_lines.append("**Evidence found:**")
        for ev in evidence:
            kind = ev.get("kind", "unknown")
            file_path = ev.get("file", "unknown")
            line = ev.get("line")
            if line:
                evidence_lines.append(f"- {kind}: `{file_path}:{line}`")
            else:
                evidence_lines.append(f"- {kind}: `{file_path}`")
    else:
        evidence_lines.append("**No evidence found** — capability not wired")

    # Build issue body
    body = f"""## Finding

**Capability:** {capability}
**Claim source:** [{source['file']}:{source['line']}](../{source['file']}#L{source['line']})
**Status:** ❌ broken

## Evidence

{chr(10).join(evidence_lines)}

## Details

{notes}

## Impact

Users following the documentation will expect this capability to work, but it is \
currently broken or unreachable. This creates a gap between \
documented and actual functionality.

## Suggested Fix

1. Verify the evidence and notes above to understand the root cause
2. Either:
   - Wire the capability properly (add missing endpoint/service/registration), OR
   - Remove the claim from documentation if the capability is not intended to be available
3. Update verification inventory to reflect the fix
4. Run the claims audit again to verify status is now ✅ wired

## Related

- Verification report: [docs/verification.md](../docs/verification.md)
- Verification inventory: [docs/verification-inventory.json](../docs/verification-inventory.json)
- Parent issue: https://github.com/mrveiss/AutoBot-AI/issues/7359

*Filed by `/claims-audit` on {datetime.now(timezone.utc).strftime('%Y-%m-%d')}*
"""

    return body


def file_issue(claim_data: Dict, repo: str, dry_run: bool = False) -> Optional[str]:
    """
    File a discovery issue for a broken claim in *repo*.

    Returns the issue URL if created, None if skipped or failed.
    """
    title = issue_title(claim_data["claim"])

    # Check for duplicates first
    try:
        existing_url = check_duplicate_issue(title, repo)
    except DuplicateSearchFailed as e:
        print(f"  ❌ Not filed, the search for duplicates failed: {e}", file=sys.stderr)  # noqa: print
        return None
    if existing_url:
        print(f"  ⏭️  Skipped (duplicate found): {existing_url}")  # noqa: print
        return existing_url

    # Generate issue body
    body = create_issue_body(claim_data)

    if dry_run:
        print(f"  [DRY RUN] Would file issue in {repo}:")  # noqa: print
        print(f"    Title: {title}")  # noqa: print
        print("    Labels: tech-debt, docs")  # noqa: print
        print(f"    Body preview: {body[:200]}...")  # noqa: print
        return None

    # File the issue using gh CLI
    try:
        result = subprocess.run(
            [
                "gh",
                "issue",
                "create",
                "--repo",
                repo,
                "--title",
                title,
                "--label",
                "tech-debt,docs",
                "--body",
                body,
            ],
            capture_output=True,
            text=True,
            check=True,
        )

        issue_url = result.stdout.strip()
        print(f"  ✅ Filed: {issue_url}")  # noqa: print
        return issue_url

    except subprocess.CalledProcessError as e:
        print(f"  ❌ Failed to file issue: {e.stderr}", file=sys.stderr)  # noqa: print
        return None


def process_broken_claims(inventory: Dict, repo: str, dry_run: bool = False) -> List[Dict]:
    """
    Process all broken claims and file issues for them in *repo*.

    Returns a list of filed issues with metadata.
    """
    claims = inventory.get("claims", [])
    filed_issues = []

    for claim in claims:
        if claim.get("status") != "broken":
            continue

        # Skip if already has a discovery issue
        if claim.get("discovery_issue"):
            print(f"  ⏭️  Skipped (already filed): {claim['capability']}")  # noqa: print
            continue

        print(f"📝 Processing: {claim['capability']}")  # noqa: print

        issue_url = file_issue(claim, repo, dry_run=dry_run)

        if issue_url:
            # Update the claim with the discovery issue URL
            claim["discovery_issue"] = issue_url
            filed_issues.append({"capability": claim["capability"], "url": issue_url})

    return filed_issues


def main():
    parser = argparse.ArgumentParser(
        description="File discovery issues for broken claims",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    # No default: the place an issue goes to is decided once per run, not taken from where the script happens to sit.
    parser.add_argument(
        "--repo", required=True, metavar="OWNER/NAME", help="Repository whose files change when the claims are fixed"
    )
    parser.add_argument(
        "--inventory-path",
        type=Path,
        default=Path("docs/verification-inventory.json"),
        help="Path to verification inventory JSON file",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print what would be filed without creating issues")

    args = parser.parse_args()

    # Load inventory
    print(f"📂 Loading inventory from {args.inventory_path}")  # noqa: print
    try:
        inventory = load_inventory(args.inventory_path)
    except FileNotFoundError as e:
        print(f"❌ Error: {e}", file=sys.stderr)  # noqa: print
        return 1

    # Process broken claims
    print("\n🔍 Processing broken claims...")  # noqa: print
    filed_issues = process_broken_claims(inventory, args.repo, dry_run=args.dry_run)

    # Save updated inventory (unless dry run)
    if not args.dry_run and filed_issues:
        print("\n💾 Updating inventory...")  # noqa: print
        save_inventory(inventory, args.inventory_path)
        print(f"  ✅ Saved to {args.inventory_path}")  # noqa: print

    # Print summary
    print(f"\n{'=' * 60}")  # noqa: print
    print("Summary:")  # noqa: print
    print(
        f"  Total broken claims: {len([c for c in inventory['claims'] if c.get('status') == 'broken'])}"
    )  # noqa: print
    print(f"  Issues filed this run: {len(filed_issues)}")  # noqa: print

    # A dry run files nothing on purpose; otherwise a broken claim without an issue is a failure.
    unfiled = [c for c in inventory["claims"] if c.get("status") == "broken" and not c.get("discovery_issue")]
    failed = bool(unfiled) and not args.dry_run

    if filed_issues:
        print("\nFiled issues:")  # noqa: print
        for issue in filed_issues:
            print(f"  - {issue['capability']}")  # noqa: print
            print(f"    → {issue['url']}")  # noqa: print

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
