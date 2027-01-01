# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A package path that ends like a static file reaches the backend, proxied as the rest of ``/api/`` is (#18015)."""

from __future__ import annotations

import re

import pytest
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import code_lines

_FRONTEND = "autobot-slm-backend/ansible/roles/frontend/templates/nginx-frontend.conf.j2"
_DOCKER = "docker/nginx/nginx-locations.conf"


def _directives(rel: str, header: str) -> list[str]:
    """The directives of the location that starts with *header*, comments left out."""
    text = (repo_root() / rel).read_text(encoding="utf-8")
    body = re.search(rf"^([ \t]*){re.escape(header)} \{{\n(.*?)\n\1\}}", text, re.M | re.S).group(2)
    return [line.text.strip() for line in code_lines(body, name=rel) if line.text.strip()]


@pytest.mark.parametrize("rel", [_FRONTEND, _DOCKER])
def test_package_paths_are_proxied_exactly_as_the_api_is(rel: str) -> None:
    """``^~`` is what keeps the static-asset regex locations from taking them."""
    api = _directives(rel, "location /api/")
    packages = _directives(rel, "location ^~ /api/packages/")

    if rel == _DOCKER:  # there proxy_pass names the upstream path, which each location repeats
        packages = [line.replace("/api/packages/;", "/api/;") for line in packages]
    assert packages == api
