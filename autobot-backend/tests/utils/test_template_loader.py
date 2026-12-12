# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18290: the template loader reads the directory the templates are tracked in."""

from autobot_shared.paths import backend_templates_dir
from utils import template_loader

_CSS = "dashboards/styles/performance_dashboard.css"


def test_templates_dir_is_the_tracked_backend_resources_directory() -> None:
    assert template_loader.TEMPLATES_DIR == backend_templates_dir()
    assert template_loader.TEMPLATES_DIR.parts[-3:] == ("autobot-backend", "resources", "templates")
    assert template_loader.TEMPLATES_DIR.is_dir()


def test_a_tracked_template_exists_and_loads() -> None:
    assert template_loader.template_exists(_CSS) is True
    assert template_loader.load_template(_CSS).strip()


def test_a_missing_template_does_not_exist() -> None:
    assert template_loader.template_exists("dashboards/styles/no_such_dashboard.css") is False
