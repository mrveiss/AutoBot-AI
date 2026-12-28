#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
Post health check results to MVA-12 and file issues for anomalies
"""

import logging
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))

from daily_health_check import HEALTH_REPORT_PATH  # noqa: E402
from gh_retry import run_gh  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


def post_to_github(issue_number, comment_body):
    """Post comment to GitHub issue"""
    try:
        # attempts=1: a comment is not safe to repeat (a 502 can follow a post that landed), so it is not retried.
        args = ["issue", "comment", str(issue_number), "--body", comment_body]
        result = run_gh(args, timeout=30, check=False, attempts=1)
        if result.returncode == 0:
            logger.info(f"Posted comment to issue #{issue_number}")
            return True
        else:
            logger.error(f"Failed to post comment: {result.stderr}")
            return False
    except Exception as e:
        logger.error(f"Error posting to GitHub: {e}")
        return False


def file_issue(title, body):
    """File a new GitHub issue"""
    try:
        # attempts=1: a create is not safe to repeat blind (see pipeline-scripts/audit_issue_lookup.create_issue_once).
        result = run_gh(["issue", "create", "--title", title, "--body", body], timeout=30, check=False, attempts=1)
        if result.returncode == 0:
            logger.info(f"Filed issue: {title}")
            return True
        else:
            logger.error(f"Failed to file issue: {result.stderr}")
            return False
    except Exception as e:
        logger.error(f"Error filing issue: {e}")
        return False


def main():
    # Read the health check report
    report_file = HEALTH_REPORT_PATH
    if not report_file.exists():
        logger.error("Health check report not found")
        return 1

    report = report_file.read_text()

    # Parse the report to extract issues
    issues = []
    has_failures = "❌" in report
    if "Issues Found" in report:
        lines = report.split("Issues Found")[1].split("\n")
        for line in lines:
            if line.startswith("- "):
                issues.append(line[2:].strip())

    # Try to post to MVA-12 if it exists, otherwise to a discovery issue
    # First check if MVA-12 exists
    check_mva12 = run_gh(["issue", "view", "12"], timeout=10, check=False)

    if check_mva12.returncode == 0:
        # MVA-12 exists, post to it
        mva_issue = "12"
        success = post_to_github(mva_issue, report)
        if success:
            logger.info(f"Posted health check report to issue #{mva_issue}")
        else:
            logger.warning("Failed to post to MVA-12")
    else:
        logger.info("MVA-12 not found in GitHub, creating standalone health check report")
        # Create a new discovery issue with the report instead
        report_title = "discovery(health-check): Daily health check report"
        file_issue(report_title, report)

    # File issues for each detected anomaly
    if issues and has_failures:
        logger.info(f"Found {len(issues)} issues to file")
        for issue in issues:
            # File discovery issue for each anomaly
            title = f"discovery(health-check): {issue[:60]}"
            body = (
                f"Detected by daily health check:\n\n**Issue:** {issue}\n\n"
                f"**Timestamp:** {datetime.now().isoformat()}\n\nPlease investigate and fix the underlying cause."
            )
            file_issue(title, body)
    else:
        logger.info("No critical issues detected")

    return 0


if __name__ == "__main__":
    exit(main())
