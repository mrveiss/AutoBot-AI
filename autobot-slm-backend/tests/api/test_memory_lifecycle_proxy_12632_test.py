# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM aggregator degrades and composes (#12632, umbrella #12630).

Two properties carry the weight:

* **It never raises to the client.** A monitoring surface that 5xxs when a node is
  down tells an operator less than one that says which node it could not read.
* **`degraded` composes.** The node reports its own partial reads (#12631). A proxy
  that only surfaced transport failures would show a node whose decay section is
  broken as perfectly healthy — the node would be shouting and the operator's
  screen would be calm.

The second is the one worth testing hardest, because the first fails loudly and
the second fails silently.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import httpx
import pytest

pytest.importorskip("httpx")

from api import memory_lifecycle_proxy as proxy  # noqa: E402


class _Response:
    def __init__(self, status_code: int, payload: Any = None, *, bad_json: bool = False):
        self.status_code = status_code
        self._payload = payload
        self._bad_json = bad_json

    def json(self) -> Any:
        if self._bad_json:
            raise ValueError("not json")
        return self._payload


class _Client:
    """Stands in for httpx.AsyncClient, returning a scripted response or raising."""

    def __init__(self, result):
        self._result = result

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def request(self, *_a, **_k):
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


def _install(monkeypatch, result, *, key: str = "k", url: str = "https://node") -> None:
    from services import main_backend_client as backend

    # The call is the one SLM->backend client's (#20760), and its transport the shared node
    # client (#14886): the key is read where the client reads it, the URL where it resolves it.
    (
        monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", key)
        if key
        else monkeypatch.delenv("AUTOBOT_INTERNAL_API_KEY", raising=False)
    )
    monkeypatch.setattr(backend, "backend_url", lambda: url)
    monkeypatch.setattr(proxy, "backend_url", lambda: url)
    monkeypatch.setattr(backend.node_proxy, "node_client", lambda **_k: _Client(result))


async def _answer() -> Dict[str, Any]:
    """The route's answer as the page gets it."""
    return (await proxy.get_memory_lifecycle(limit=5, _user=None)).model_dump(mode="json")


_CONFIG = {"epoch_set": True, "quality_floor": 0.1, "max_age_days": 180, "max_per_run": 100, "scan_limit": 5000}
_HEALTHY: Dict[str, Any] = {
    "reinforcement": {"hot": [{"fact_id": "a"}], "cold": [{"fact_id": "b"}]},
    "decay": {"last_run": "2026-08-19T00:00:00Z", "config": _CONFIG, "prune_preview": []},
    "degraded": False,
}


@pytest.mark.asyncio
async def test_a_healthy_node_is_reported_healthy(monkeypatch):
    _install(monkeypatch, _Response(200, _HEALTHY))
    body = await _answer()

    assert body["degraded"] is False
    assert [fact["fact_id"] for fact in body["nodes"][0]["reinforcement"]["hot"]] == ["a"]
    assert body["nodes"][0]["error"] is None


@pytest.mark.asyncio
async def test_a_partially_degraded_node_is_not_reported_healthy(monkeypatch):
    """The composition property. This is the one that fails silently."""
    _install(monkeypatch, _Response(200, {**_HEALTHY, "degraded": True}))
    body = await _answer()

    assert body["degraded"] is True, "a degraded node was reported as healthy by the aggregator"
    assert body["nodes"][0]["degraded"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,expected,http_status",
    [
        (httpx.ConnectError("refused"), "node_unreachable", None),
        (httpx.TimeoutException("slow"), "node_timeout", None),
        (_Response(401), "node_status", 401),
        (_Response(403), "node_status", 403),
        (_Response(404), "node_status", 404),
        (_Response(200, None, bad_json=True), "node_bad_payload", None),
        (_Response(200, ["no", "object"]), "node_bad_payload", None),
        (_Response(200, {"decay": "no section"}), "node_bad_payload", None),
        (_Response(200, {}), "node_bad_payload", None),
        (_Response(200, {"detail": "unavailable"}), "node_bad_payload", None),
    ],
)
async def test_every_failure_mode_degrades_rather_than_raising(monkeypatch, failure, expected, http_status):
    """Each cause is reported distinctly.

    401 means the node refused the key, 404 means it predates #12631, a timeout
    means it is alive but slow — an operator acts differently on each, so
    collapsing them all into "unreachable" would throw away the diagnosis.
    """
    _install(monkeypatch, failure)
    body = await _answer()

    assert body["degraded"] is True
    assert body["nodes"][0]["error"] == expected
    assert body["nodes"][0]["http_status"] == http_status


def test_every_cause_the_shared_client_can_give_has_a_name_here():
    """#14888: a new `REASON_*` there would otherwise be an error in the route instead of a cause on the page."""
    from autobot_shared import node_proxy

    reasons = {value for name, value in vars(node_proxy).items() if name.startswith("REASON_")}
    assert len(reasons) >= 5
    assert reasons <= {cause.value for cause in proxy.NodeReadFailure}


@pytest.mark.asyncio
async def test_one_odd_figure_does_not_hide_the_other_facts(monkeypatch):
    odd = {"fact_id": "a", "quality_score": "high", "effective_score": float("nan"), "access_count": "3"}
    payload = {**_HEALTHY, "reinforcement": {"hot": [odd, {"fact_id": "b", "quality_score": 0.5}], "cold": []}}
    _install(monkeypatch, _Response(200, payload))
    node = (await _answer())["nodes"][0]

    assert node["error"] is None
    first, second = node["reinforcement"]["hot"]
    assert (first["quality_score"], first["effective_score"], first["access_count"]) == (None, None, 3)
    assert second["quality_score"] == 0.5


@pytest.mark.asyncio
async def test_a_figure_too_large_for_a_float_does_not_break_the_answer(monkeypatch):
    payload = {**_HEALTHY, "reinforcement": {"hot": [{"fact_id": "a", "access_count": 10**400}], "cold": []}}
    _install(monkeypatch, _Response(200, payload))
    assert (await _answer())["nodes"][0]["reinforcement"]["hot"][0]["access_count"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["reinforcement", "decay"])
async def test_a_node_that_leaves_out_a_section_answered_only_in_part(monkeypatch, missing):
    payload = {key: value for key, value in _HEALTHY.items() if key != missing}
    _install(monkeypatch, _Response(200, payload))
    body = await _answer()
    assert (body["degraded"], body["nodes"][0]["degraded"], body["nodes"][0]["error"]) == (True, True, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed",
    [
        {"reinforcement": {}},
        {"reinforcement": {"hot": []}},
        {"decay": {}},
        {"decay": {**_HEALTHY["decay"], "config": {}}},
        {"decay": {**_HEALTHY["decay"], "config": {"epoch_set": True}}},
        {"decay": {key: value for key, value in _HEALTHY["decay"].items() if key != "last_run"}},
        {"decay": {**_HEALTHY["decay"], "prune_candidates": 10**400}},
        {"decay": {**_HEALTHY["decay"], "config": {**_CONFIG, "max_per_run": 10**400}}},
    ],
)
async def test_an_answer_with_a_gap_is_not_reported_healthy(monkeypatch, changed):
    """The page shows "No facts" and "Never completed" for a healthy node, and neither is known here."""
    _install(monkeypatch, _Response(200, {**_HEALTHY, **changed}))
    body = await _answer()
    assert (body["degraded"], body["nodes"][0]["degraded"], body["nodes"][0]["error"]) == (True, True, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("reported", [None, 0, 250])
async def test_how_many_facts_qualify_is_passed_on_and_unknown_is_not_zero(monkeypatch, reported):
    payload = {**_HEALTHY, "decay": {**_HEALTHY["decay"], "prune_candidates": reported}}
    _install(monkeypatch, _Response(200, payload))
    assert (await _answer())["nodes"][0]["decay"]["prune_candidates"] == reported


@pytest.mark.asyncio
async def test_a_node_cannot_name_itself_or_a_cause(monkeypatch):
    _install(monkeypatch, _Response(200, {**_HEALTHY, "node": "https://other", "error": "node_timeout"}))
    node = (await _answer())["nodes"][0]

    assert (node["node"], node["error"]) == ("https://node", None)


@pytest.mark.asyncio
async def test_a_missing_internal_key_is_named_as_config_not_as_a_node_fault(monkeypatch):
    """Otherwise an operator checks the node when the fault is a variable here."""
    _install(monkeypatch, _Response(200, _HEALTHY), key="")
    body = await _answer()

    assert body["degraded"] is True
    assert body["nodes"][0]["error"] == "internal_api_key_not_configured"


@pytest.mark.asyncio
async def test_an_unreachable_node_still_has_every_section_key(monkeypatch):
    """A consumer must never branch on whether a key exists.

    A missing `reinforcement` and an empty one mean the same thing to a reader
    and different things to code.
    """
    _install(monkeypatch, httpx.ConnectError("refused"))
    node = (await _answer())["nodes"][0]

    assert node["reinforcement"] == {"hot": [], "cold": [], "facts_read": None, "scan_limit_reached": None}
    assert set(node["decay"]) >= {"last_run", "config", "prune_preview"}


@pytest.mark.asyncio
async def test_the_payload_nests_per_node(monkeypatch):
    """Fleet-aware in shape even at one node, so a second is a loop here rather
    than a breaking change to every consumer."""
    _install(monkeypatch, _Response(200, _HEALTHY))
    body = await _answer()

    assert isinstance(body["nodes"], list)
    assert body["nodes"][0]["node"] == "https://node"


def test_this_module_holds_no_opinion_about_tls(monkeypatch):
    """Verify by default, opt out explicitly — and decided somewhere else.

    An earlier revision read its own `AUTOBOT_NODE_PROXY_VERIFY_TLS` with a
    "false" default, shipping verification OFF unless an operator opted in — the
    inverse of the `voice_proxy` pattern this module cites, on the channel that
    carries the internal API key (#14653). A per-module switch is how that
    happens, so the assertion is now that this module has no switch at all: the
    policy lives in `autobot_shared.node_proxy`, whose own guard pins the
    default. `autobot_shared/node_proxy_test.py` is the other half of this.
    """
    from autobot_shared import node_proxy

    monkeypatch.delenv("AUTOBOT_SKIP_TLS_VERIFY", raising=False)
    assert node_proxy.verify_tls() is True, "TLS verification is off by default"

    monkeypatch.setenv("AUTOBOT_SKIP_TLS_VERIFY", "true")
    assert node_proxy.verify_tls() is False, "the documented opt-out no longer works"


def test_no_private_tls_or_timeout_switch_is_reintroduced():
    """One switch for every node proxy, not a second one only this module reads.

    A per-module variable means an operator disabling verification for a
    self-signed dev node silently leaves this proxy verifying, or vice versa.
    Read from the AST rather than the text: the module's own comment names the
    rejected variable to explain why it is gone, and a substring check would
    trip on that explanation rather than on any code.
    """
    import ast

    source = (Path(__file__).resolve().parents[2] / "api" / "memory_lifecycle_proxy.py").read_text(encoding="utf-8")
    read_vars = {
        node.args[0].value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"getenv", "get"}
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }
    private = {v for v in read_vars if "TLS" in v or "TIMEOUT" in v}
    assert not private, f"a private TLS/timeout switch was reintroduced: {sorted(private)}"
    assert "services.main_backend_client" in source, "the one SLM->backend client (#20760) is no longer used here"
    client = (Path(__file__).resolve().parents[2] / "services" / "main_backend_client.py").read_text(encoding="utf-8")
    assert "node_proxy.node_client()" in client, "the client no longer uses the shared node transport (#14886)"


def test_the_proxy_limit_ceiling_is_the_shared_one_the_node_enforces():
    """#14887: `limit` is forwarded unchanged, so the proxy must not accept more than the node.

    Both tiers bind to ``QueryDefaults.MAX_SEARCH_LIMIT``; the node side asserts the same
    in ``autobot-backend/api/memory_lifecycle_test.py``. Read from the enforced route
    parameter, not the source text.
    """
    from autobot_shared.api_routing.router_routes import effective_routes
    from autobot_shared.ssot_constants import QueryDefaults

    route = next(
        m.route for m in effective_routes(proxy.router) if getattr(m.route, "path", None) == "/memory/lifecycle"
    )
    limit = next(p for p in route.dependant.query_params if p.name == "limit")
    ceiling = next(m.le for m in limit.field_info.metadata if getattr(m, "le", None) is not None)
    assert ceiling == QueryDefaults.MAX_SEARCH_LIMIT


def test_the_proxy_limit_ceiling_is_bound_to_the_constant_not_a_matching_literal():
    """A literal equal to the constant today would pass the value check above; this does not (#14887)."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(proxy))
    handler = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and any("/lifecycle" in ast.unparse(d) for d in node.decorator_list)
    )
    args = handler.args.args
    default = handler.args.defaults[[a.arg for a in args].index("limit") - (len(args) - len(handler.args.defaults))]
    le = next(kw.value for kw in default.keywords if kw.arg == "le")
    assert ast.unparse(le) == "QueryDefaults.MAX_SEARCH_LIMIT", f"limit ceiling is {ast.unparse(le)}, not the constant"
