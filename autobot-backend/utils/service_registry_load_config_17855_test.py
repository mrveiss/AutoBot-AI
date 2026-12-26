# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
"""#17855: `ServiceRegistry._load_config_file` reads through the shared loader.

A service in the file is added or updated; a missing file changes nothing, raises nothing and is
never created on disk (the behaviour the shared loader exists to guarantee).
"""

import json
import logging

from utils.service_registry import ServiceConfig, ServiceRegistry


def _registry() -> ServiceRegistry:
    registry = ServiceRegistry.__new__(ServiceRegistry)
    registry.services = {
        "web": ServiceConfig(name="web", host="old", port=1, scheme="http", health_endpoint="/h"),
    }
    registry.logger = logging.getLogger("test")
    return registry


def test_a_yaml_file_updates_and_adds_services(tmp_path):
    path = tmp_path / "services.yaml"
    path.write_text("services:\n  web:\n    host: new\n    port: 8080\n  db:\n    host: dbhost\n    port: 5432\n")
    registry = _registry()
    registry._load_config_file(str(path))
    assert (registry.services["web"].host, registry.services["web"].port) == ("new", 8080)
    assert (registry.services["db"].host, registry.services["db"].port) == ("dbhost", 5432)


def test_a_new_service_takes_the_defaults_the_file_names(tmp_path):
    """#23767: the file's nested defaults were read with a dotted key, so a service without a host got none."""
    path = tmp_path / "services.yaml"
    path.write_text("services:\n  db: {}\n")
    registry = _registry()
    registry._load_config_file(str(path))
    db = registry.services["db"]
    assert (db.host, db.port, db.scheme, db.health_endpoint) == ("127.0.0.1", 80, "http", "/health")

    path.write_text(
        "infrastructure:\n  defaults:\n    localhost: lhost\n  ports:\n    default: 81\n"
        "deployment:\n  default_scheme: https\n  default_health_endpoint: /up\nservices:\n  db: {}\n"
    )
    registry = _registry()
    registry._load_config_file(str(path))
    db = registry.services["db"]
    assert (db.host, db.port, db.scheme, db.health_endpoint) == ("lhost", 81, "https", "/up")


def test_a_json_file_is_read_as_json(tmp_path):
    path = tmp_path / "services.json"
    path.write_text(json.dumps({"services": {"web": {"host": "jhost"}}}))
    registry = _registry()
    registry._load_config_file(str(path))
    assert registry.services["web"].host == "jhost"


def test_a_missing_file_changes_nothing_and_is_not_created(tmp_path):
    path = tmp_path / "absent.yaml"
    registry = _registry()
    registry._load_config_file(str(path))
    assert registry.services["web"].host == "old" and not path.exists()
