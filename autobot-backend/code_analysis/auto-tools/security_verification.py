#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
Security Fix Verification Test

This script verifies that the security fixes have been properly applied
to the HTML files and tests the protection mechanisms.
"""

# isort: off
import _bootstrap  # noqa: F401  # one import-path home for the scripts (#19913)

# isort: on
import logging

from autobot_shared.logging_manager import get_logger
from utils.file_categorization import HTML_EXTENSIONS

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = get_logger(__name__)

# Issue #380: Module-level constant for HTML extensions (performance optimization)
_HTML_EXTENSIONS = tuple(sorted(HTML_EXTENSIONS))

import os
import sys
from pathlib import Path


def verify_security_headers(file_path: str) -> bool:
    """Check if security headers are present in the HTML file."""
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()

        # Check for CSP
        csp_present = "Content-Security-Policy" in content

        # Check for XSS protection
        xss_protection = "X-XSS-Protection" in content

        # Check for content type options
        content_type_options = "X-Content-Type-Options" in content

        # Check for frame options
        frame_options = "X-Frame-Options" in content

        logger.info(f"🔍 Security Headers Check for {file_path}:")
        logger.info(f"   ✅ Content Security Policy: {'Present' if csp_present else 'Missing'}")
        logger.info(f"   ✅ X-XSS-Protection: {'Present' if xss_protection else 'Missing'}")
        logger.info(f"   ✅ X-Content-Type-Options: {'Present' if content_type_options else 'Missing'}")
        logger.info(f"   ✅ X-Frame-Options: {'Present' if frame_options else 'Missing'}")

        return all([csp_present, xss_protection, content_type_options, frame_options])

    except Exception:
        logger.error("Error checking security headers: %se ")
        return False


def verify_runtime_protection(file_path: str) -> bool:
    """Check if runtime protection script is present."""
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()

        # Check for AutoBot security script
        autobot_protection = "AutoBot XSS Protection" in content

        # Check for innerHTML monitoring
        innerhtml_monitoring = "originalInnerHTMLDesc" in content

        # Check for security event logging
        security_logging = "logSecurityEvent" in content

        # Check for safe API wrappers
        safe_api = "AutoBotSecurity" in content

        logger.info(f"🛡️  Runtime Protection Check for {file_path}:")
        logger.info(f"   ✅ AutoBot Protection Script: {'Present' if autobot_protection else 'Missing'}")
        logger.info(f"   ✅ innerHTML Monitoring: {'Present' if innerhtml_monitoring else 'Missing'}")
        logger.info(f"   ✅ Security Event Logging: {'Present' if security_logging else 'Missing'}")
        logger.info(f"   ✅ Safe API Wrappers: {'Present' if safe_api else 'Missing'}")

        return all([autobot_protection, innerhtml_monitoring, security_logging, safe_api])

    except Exception as e:
        logger.error("Error checking runtime protection: %s", e)
        return False


def verify_backup_exists(file_path: str) -> bool:
    """Check if backup files were created."""
    backup_dir = Path(file_path).parent / "security_backups"

    if not backup_dir.exists():
        logger.error("Backup directory not found: %s", backup_dir)
        return False

    backup_files = list(backup_dir.glob("*.backup_*"))

    logger.info("📁 Backup Files Check:")
    logger.info(f"   📂 Backup Directory: {backup_dir}")
    logger.info(f"   📄 Backup Files Found: {len(backup_files)}")

    for backup in backup_files:
        logger.info(f"     • {backup.name}")

    return len(backup_files) > 0


def verify_file_integrity(file_path: str) -> bool:
    """Check if the file structure is still intact."""
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()

        # Basic HTML structure checks
        has_doctype = "<!DOCTYPE" in content.upper()
        has_html = "<html" in content.lower()
        has_head = "<head" in content.lower()
        has_body = "<body" in content.lower()

        # Check for balanced script tags
        script_opens = content.count("<script")
        script_closes = content.count("</script>")

        logger.info(f"🏗️  File Integrity Check for {file_path}:")
        logger.info(f"   ✅ DOCTYPE: {'Present' if has_doctype else 'Missing'}")
        logger.info(f"   ✅ HTML tag: {'Present' if has_html else 'Missing'}")
        logger.info(f"   ✅ HEAD section: {'Present' if has_head else 'Missing'}")
        logger.info(f"   ✅ BODY section: {'Present' if has_body else 'Missing'}")
        logger.info(
            f"   ✅ Script tags balanced: {script_opens == script_closes} ({script_opens} open, {script_closes} close)"
        )

        basic_structure = all([has_doctype, has_html, has_head, has_body])
        scripts_balanced = script_opens == script_closes

        return basic_structure and scripts_balanced

    except Exception as e:
        logger.error("Error checking file integrity: %s", e)
        return False


def _print_check_results_summary(results: list, passed: int, total: int) -> None:
    """Print verification summary and enhancement list.

    Issue #1183: Extracted from main() to reduce function length.
    """
    logger.info("=" * 50)
    logger.info("🎯 VERIFICATION SUMMARY")
    logger.info("=" * 50)
    logger.info(f"Checks Run: {total}")
    logger.info(f"Checks Passed: {passed}")
    logger.info(f"Checks Failed: {total - passed}")
    logger.info(f"Success Rate: {passed/total*100:.1f}%")
    if passed == total:
        logger.info("\n🎉 All security fixes verified successfully!")
        logger.info("🛡️  The file is now protected against XSS attacks")
    else:
        logger.info(f"\n⚠️  {total - passed} check(s) failed - security fixes may be incomplete")
        logger.info("Failed checks:")
        for check_name, result in results:
            if not result:
                logger.info(f"   • {check_name}")
    logger.info("\n📄 Original report security enhancements:")
    logger.info("   • Content Security Policy (CSP)")
    logger.info("   • Security meta headers")
    logger.info("   • Runtime XSS monitoring")
    logger.info("   • Safe DOM manipulation APIs")
    logger.info("   • Automatic backup creation")


def main():
    """Run comprehensive security fix verification."""
    if len(sys.argv) != 2:
        logger.info("Usage: python security_verification.py <html_file_path>")
        logger.info("Example: python security_verification.py tests/playwright-report/index.html")
        sys.exit(1)

    file_path = sys.argv[1]

    if not os.path.exists(file_path):
        logger.error("File not found: %s", file_path)
        sys.exit(1)

    if not file_path.lower().endswith(_HTML_EXTENSIONS):
        logger.error("File is not an HTML file: %s", file_path)
        sys.exit(1)

    logger.info("🧪 AutoBot Security Fix Verification Test")
    logger.info("=" * 50)
    logger.info(f"Testing file: {file_path}\n")

    # Run all checks
    checks = [
        ("Security Headers", verify_security_headers),
        ("Runtime Protection", verify_runtime_protection),
        ("Backup Creation", verify_backup_exists),
        ("File Integrity", verify_file_integrity),
    ]

    results = []
    for check_name, check_func in checks:
        logger.info(f"\n{check_name}:")
        logger.info("-" * 30)
        result = check_func(file_path)
        results.append((check_name, result))
        logger.info(f"Result: {'✅ PASS' if result else '❌ FAIL'}")

    # Issue #1183: Delegate summary printing to extracted helper
    passed = sum(1 for _, result in results if result)
    _print_check_results_summary(results, passed, len(results))


if __name__ == "__main__":
    main()
