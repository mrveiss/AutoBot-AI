# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The HTTP verb of a frontend call is read over the whole statement (#13043).

Each case goes through ``FrontendAPICallScanner``, the production entry point.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from api.codebase_analytics.api_endpoint_scanner import FrontendAPICallScanner

#: id -> (source, [(line, method, path)]). The line is the line the call starts on.
_CASES = {
    "verb-method-path-on-next-line": (
        "const a = await apiClient.post(\n  '/api/a',\n  body,\n)\n",
        [(1, "POST", "/api/a")],
    ),
    "type-arguments-over-lines": (
        "const a = await api.get<{\n  items: Array<string>\n}>(\n  `/api/a/${id}`,\n)\n",
        [(1, "GET", "/api/a/${id}")],
    ),
    "verb-as-first-argument": (
        "await apiClient.call(\n  'delete',\n  '/api/a',\n)\nplanRequest(api, 'put', '/api/b', body)\n",
        [(1, "DELETE", "/api/a"), (5, "PUT", "/api/b")],
    ),
    "fetch-options-on-later-lines": (
        "await fetch('/api/a', {\n  headers: { method: 'not-this' },\n  body: JSON.stringify(x),\n"
        "  method: 'PATCH',\n})\n",
        [(1, "PATCH", "/api/a")],
    ),
    "fetch-without-a-method-is-get": (
        "await fetchWithAuth('/api/a', {\n  signal,\n})\nawait fetch('/api/b')\n",
        [(1, "GET", "/api/a"), (4, "GET", "/api/b")],
    ),
    "outside-the-api-only-a-named-verb-counts": (
        "await fetch('/health', { method: 'GET' })\nawait fetch('/health')\nawait fetch('/health', { headers })\n"
        "await fetch('/health', init)\nawait fetch('/health', { method: 'POST' })\n",
        [(1, "GET", "/health"), (5, "POST", "/health")],
    ),
    "another-caller-with-a-method-option": (
        "await request('/api/a', {\n  method: 'post',\n})\n",
        [(1, "POST", "/api/a")],
    ),
    "the-last-method-counts": (
        "await fetch('/api/a', { method: 'GET', method: 'DELETE' })\n"
        "await fetch('/api/b', { ...init, method: 'PUT' })\n",
        [(1, "DELETE", "/api/a"), (2, "PUT", "/api/b")],
    ),
    "a-quoted-method-key": (
        "await fetch('/api/a', { 'method': 'POST' })\nawait fetch('/api/b', { \"method\": \"PUT\" })\n",
        [(1, "POST", "/api/a"), (2, "PUT", "/api/b")],
    ),
    "a-body-longer-than-the-window": (
        f"await fetch('/api/a', {{ method: 'POST', body: JSON.stringify({{ text: '{'x' * 2500}' }}) }})\n"
        f"await fetch('/api/b', {{ body: JSON.stringify({{ text: '{'x' * 2500}' }}) }})\n",
        [(1, "POST", "/api/a"), (2, "UNKNOWN", "/api/b")],
    ),
    "a-bracket-in-a-pattern": (
        "await fetch('/api/a', { method: 'POST', body: s.replace(/\\(/g, '') })\n",
        [(1, "POST", "/api/a")],
    ),
    "method-as-a-value-is-no-key": (
        "await fetch('/api/a', { mode: x ? 'method' : 'POST', body: req.method })\n",
        [(1, "GET", "/api/a")],
    ),
    "two-calls-on-one-line": (
        "get('/api/a'); post('/api/a')\n",
        [(1, "GET", "/api/a"), (1, "POST", "/api/a")],
    ),
    "wrapped-path": (
        "return apiClient.get<T>(\n  withSourceId('/api/a'),\n)\n",
        [(1, "GET", "/api/a")],
    ),
    "a-client-s-own-method": (
        "return this.get('/api/a')\nconst r = await post<T>('/api/b', body)\n",
        [(1, "GET", "/api/a"), (2, "POST", "/api/b")],
    ),
    # Near misses: nothing here says which verb is used.
    "options-in-a-variable": ("await fetch('/api/a', init)\n", [(1, "UNKNOWN", "/api/a")]),
    "method-in-a-variable": ("await fetch('/api/a', {\n  method,\n})\n", [(1, "UNKNOWN", "/api/a")]),
    "options-spread": ("await fetch('/api/a', { ...init })\n", [(1, "UNKNOWN", "/api/a")]),
    "options-spread-after-the-method": (
        "await fetch('/api/a', { method: 'GET', ...init })\n",
        [(1, "UNKNOWN", "/api/a")],
    ),
    "method-of-a-later-statement": (
        "const A = '/api/a'\nawait send(other, {\n  method: 'DELETE',\n})\n",
        [(1, "UNKNOWN", "/api/a")],
    ),
    "a-path-in-a-list": ("const routes = [\n  'get',\n  '/api/a',\n]\n", [(3, "UNKNOWN", "/api/a")]),
    "a-translation-key-is-no-path": ("client.get(t('some.key'))\n", []),
}


def _scan(root: Path, source: str, name: str = "useThing.ts") -> list[tuple[int, str, str]]:
    path = root / "autobot-frontend" / "src" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    scanner = FrontendAPICallScanner(project_root=root)
    return [(c.line_number, c.method, c.path) for c in scanner.scan_all_calls()]


@pytest.mark.parametrize(("source", "expected"), list(_CASES.values()), ids=list(_CASES))
def test_the_verb_is_read_over_the_statement(tmp_path: Path, source: str, expected: list) -> None:
    assert _scan(tmp_path, source) == expected


def test_generated_schema_types_are_not_calls(tmp_path: Path) -> None:
    """The schema lists every served path; counted as calls it marks every route as used."""
    schema = 'export interface paths {\n    "/api/a": {\n    };\n}\n'
    assert _scan(tmp_path, schema, "types/generated/api.ts") == []
