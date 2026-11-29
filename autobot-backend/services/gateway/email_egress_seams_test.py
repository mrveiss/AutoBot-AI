# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Email and Teams Graph sends cross the egress governor (#21867, #22470, extends the #14270 seam tests).

``live_egress_seams_test`` is at the file-size ceiling, so the email seams live in this
sibling. Behaviour tests drive the producer with the governor denying and assert nothing
reaches the mail transport; the guard fails when any backend module reaches an email-send
endpoint (Graph ``sendMail``, Gmail ``messages().send``, SMTP ``sendmail`` /
``send_message``) or a Teams Graph chat/channel message post from a function with no governor verdict ahead of the send.
"""

import ast
import re
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.gateway.egress_governor import EgressVerdict, mask_email

_BACKEND = Path(__file__).resolve().parents[2]
_GOVERNOR_CALLS = {"gate", "evaluate"}
_SMTP_MODULES = {"smtplib", "aiosmtplib"}
_GRAPH_MESSAGES = re.compile(r"/teams/[^/]*/channels/[^/]*/messages\b|(?<!/api)/chats/[^/]*/messages\b")
_GRAPH_MESSAGE_ACTION = re.compile(r"/messages/[^/]*/(send|reply|replyAll|forward)\b")
_GMAIL_SENDERS = {"messages", "drafts"}
_SEND_MARKERS = ("sendMail", "messages()", "drafts()", "sendmail", "smtplib", "aiosmtplib", "/messages", "/send")


def _deny(**_kwargs):
    return EgressVerdict(allowed=False, reason="denied by test", rule="approver")


def _allow(**_kwargs):
    return EgressVerdict(allowed=True, reason="ok", rule="audit-only")


@pytest.fixture
def gmail_service_module(monkeypatch):
    """``operator_dashboard.gmail_service`` with the Google client libraries stubbed."""
    for name in (
        "google",
        "google.auth",
        "google.auth.transport",
        "google.auth.transport.requests",
        "google.oauth2",
        "google.oauth2.credentials",
        "googleapiclient",
        "googleapiclient.discovery",
        "googleapiclient.errors",
    ):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    sys.modules["google.auth.transport.requests"].Request = MagicMock()
    sys.modules["google.oauth2.credentials"].Credentials = MagicMock()
    sys.modules["googleapiclient.discovery"].build = MagicMock()
    sys.modules["googleapiclient.errors"].HttpError = type("HttpError", (Exception,), {})
    monkeypatch.delitem(sys.modules, "operator_dashboard.gmail_service", raising=False)
    import operator_dashboard.gmail_service as module

    return module


class TestGmailSeam:
    def _service(self, module):
        svc = module.GmailService.__new__(module.GmailService)
        svc._service = MagicMock()
        svc._service.users().messages().send().execute.return_value = {"id": "m1"}
        svc._service.users().messages().send.reset_mock()
        return svc

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method,args",
        [("send_message", ("a@example.com", "s", "b")), ("send_reply", ("t1", "a@example.com", "s", "b"))],
    )
    async def test_a_denied_verdict_holds_the_email(self, gmail_service_module, method, args):
        svc = self._service(gmail_service_module)
        target = "operator_dashboard.gmail_service.egress_governor.evaluate"
        with patch(target, new=AsyncMock(side_effect=_deny)) as evaluate:
            result = await getattr(svc, method)(*args)

        svc._service.users().messages().send.assert_not_called()
        assert result["error"] == "egress_denied"
        assert evaluate.await_args.kwargs["platform"] == "gmail"
        assert evaluate.await_args.kwargs["channel_id"] == mask_email("a@example.com") == "a***@example.com"

    @pytest.mark.asyncio
    async def test_an_allowed_send_is_unchanged(self, gmail_service_module):
        svc = self._service(gmail_service_module)
        with patch("operator_dashboard.gmail_service.egress_governor.evaluate", new=AsyncMock(side_effect=_allow)):
            result = await svc.send_message("a@example.com", "s", "b")

        assert result == {"id": "m1"}
        svc._service.users().messages().send.assert_called_once()


def _calls_governor(node: ast.AST, governed_helpers: set[str]) -> list[int]:
    """Line numbers of governor calls, or of calls to a helper that makes one."""
    lines = []
    for sub in ast.walk(node):
        if not (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute | ast.Name)):
            continue
        name = sub.func.attr if isinstance(sub.func, ast.Attribute) else sub.func.id
        via_governor = (
            isinstance(sub.func, ast.Attribute)
            and name in _GOVERNOR_CALLS
            and isinstance(sub.func.value, ast.Name)
            and sub.func.value.id == "egress_governor"
        )
        if via_governor or name in governed_helpers:
            lines.append(sub.lineno)
    return lines


def _uses_smtp(node: ast.AST) -> bool:
    """Whether *node* references an SMTP client module (``send_message`` alone is too common a name)."""
    return any(isinstance(n, ast.Name) and n.id in _SMTP_MODULES for n in ast.walk(node))


def _fstring_text(node: ast.JoinedStr, consts: dict[str, str]) -> str:
    """The f-string with each interpolation replaced by ``x`` (or its module constant), so a URL template is matchable."""
    parts = []
    for v in node.values:
        if isinstance(v, ast.Constant):
            parts.append(str(v.value))
        else:
            inner = getattr(v, "value", None)
            parts.append(consts.get(inner.id, "x") if isinstance(inner, ast.Name) else "x")
    return "".join(parts)


def _module_str_constants(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "text"`` assignments, so a send URL held in a constant is still recognised."""
    return {
        t.id: stmt.value.value
        for stmt in tree.body
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)
        for t in stmt.targets
        if isinstance(t, ast.Name)
    }


def _is_send_url(text: str, posts: bool) -> bool:
    """Whether a URL string is Graph ``sendMail``, a message ``send``/``reply``/``forward``, or a Teams messages post."""
    return "/sendMail" in text or bool(_GRAPH_MESSAGE_ACTION.search(text)) or (posts and _is_graph_message_post(text))


def _posts(node: ast.AST) -> bool:
    """Whether *node* issues a POST (a ``.post(...)`` call or a ``"POST"`` literal), so a messages GET is not a send."""
    return any(
        (isinstance(n, ast.Attribute) and n.attr == "post") or (isinstance(n, ast.Constant) and n.value == "POST")
        for n in ast.walk(node)
    )


def _is_graph_message_post(text: str) -> bool:
    """Whether a URL string is a Graph chat (``/chats/{id}/messages``) or channel messages endpoint."""
    return bool(_GRAPH_MESSAGES.search(text))


def _is_client_send(call: ast.Call, smtp_module: bool) -> bool:
    """Whether *call* is a Gmail ``messages()/drafts().send``, or an SMTP ``sendmail`` / ``send_message``."""
    if not isinstance(call.func, ast.Attribute):
        return False
    inner = call.func.value
    gmail = (
        call.func.attr == "send" and isinstance(inner, ast.Call) and getattr(inner.func, "attr", "") in _GMAIL_SENDERS
    )
    return gmail or call.func.attr == "sendmail" or (smtp_module and call.func.attr == "send_message")


def _is_send_node(sub: ast.AST, posts: bool, consts: dict[str, str]) -> bool:
    """Whether one AST node is a send URL (literal, f-string or module constant)."""
    if isinstance(sub, ast.Constant):
        return isinstance(sub.value, str) and _is_send_url(sub.value, posts)
    if isinstance(sub, ast.JoinedStr):
        return _is_send_url(_fstring_text(sub, consts), posts)
    return isinstance(sub, ast.Name) and sub.id in consts and _is_send_url(consts[sub.id], posts)


def _send_lines(node: ast.AST, consts: dict[str, str] | None = None) -> list[int]:
    """Line numbers where *node* reaches an email-send endpoint."""
    consts = consts or {}
    smtp_module, posts = _uses_smtp(node), _posts(node)
    return [
        sub.lineno
        for sub in ast.walk(node)
        if _is_send_node(sub, posts, consts) or (isinstance(sub, ast.Call) and _is_client_send(sub, smtp_module))
    ]


def _imported_names(tree: ast.Module) -> set[str]:
    """Names bound by ``from x import name [as alias]`` anywhere in the module."""
    return {(a.asname or a.name) for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}


def governed_helper_names(source: str) -> set[str]:
    """Names of functions in *source* that make a governor call (the helpers other modules may import)."""
    tree = ast.parse(source)
    return {
        f.name
        for f in ast.walk(tree)
        if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef) and _calls_governor(f, set())
    }


def ungoverned_email_sends(source: str, imported_helpers: frozenset[str] = frozenset()) -> list[str]:
    """Functions in *source* that send email with no governor verdict ahead of the send.

    ``imported_helpers`` are governed helpers defined in other modules; one counts only if *source* imports it.
    """
    tree = ast.parse(source)
    consts = _module_str_constants(tree)
    funcs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    helpers = {f.name for f in funcs if _calls_governor(f, set())} | (imported_helpers & _imported_names(tree))
    offenders = []
    for func in funcs:
        sends = _send_lines(func, consts)
        gates = _calls_governor(func, helpers)
        if sends and not (gates and min(gates) < min(sends)):
            offenders.append(f"{func.name}:{min(sends)}")
    return offenders


class TestEmailSendGuard:
    def test_the_guard_flags_an_ungoverned_graph_send(self):
        src = "async def f(c):\n    await c.post(f'{u}/me/sendMail', json={})\n"
        assert ungoverned_email_sends(src) == ["f:2"]

    def test_the_guard_flags_an_ungoverned_teams_graph_post(self):
        channel = "async def f(c, t, ch):\n    await c.post(f'{u}/teams/{t}/channels/{ch}/messages', json={})\n"
        chat = "async def f(c, i):\n    await c.post(f'{u}/chats/{i}/messages', json={})\n"
        assert ungoverned_email_sends(channel) == ["f:2"] and ungoverned_email_sends(chat) == ["f:2"]

    def test_a_teams_post_behind_a_verdict_helper_passes(self):
        src = (
            "class S:\n    async def g(self):\n        return await egress_governor.gate(platform='x')\n"
            "    async def f(self, c, t, ch):\n        await self.g()\n"
            "        await c.post(f'{u}/teams/{t}/channels/{ch}/messages')\n"
        )
        assert ungoverned_email_sends(src) == []

    def test_the_guard_flags_an_ungoverned_gmail_and_smtp_send(self):
        gmail = "def f(s):\n    s.users().messages().send(userId='me', body={}).execute()\n"
        smtp = "import smtplib\ndef f(m):\n    srv = smtplib.SMTP()\n    srv.send_message(m)\n"
        assert ungoverned_email_sends(gmail) == ["f:2"] and ungoverned_email_sends(smtp) == ["f:4"]

    def test_a_governor_call_after_the_send_does_not_count(self):
        src = "async def f(c):\n    await c.post('/sendMail')\n    await egress_governor.gate(platform='x')\n"
        assert ungoverned_email_sends(src) == ["f:2"]

    def test_a_verdict_ahead_of_the_send_passes_directly_or_through_a_helper(self):
        direct = "async def f(c):\n    await egress_governor.gate(platform='x')\n    await c.post('/sendMail')\n"
        helper = (
            "class S:\n    async def g(self):\n        return await egress_governor.gate(platform='x')\n"
            "    async def f(self, s):\n        await self.g()\n        s.users().messages().send()\n"
        )
        assert ungoverned_email_sends(direct) == [] and ungoverned_email_sends(helper) == []

    @pytest.mark.parametrize("action", ["send", "reply", "replyAll", "forward"])
    def test_the_guard_flags_an_ungoverned_graph_message_action(self, action):
        src = f"async def f(c, i):\n    await c.post(f'{{u}}/me/messages/{{i}}/{action}', json={{}})\n"
        assert ungoverned_email_sends(src) == ["f:2"]

    def test_the_guard_flags_an_ungoverned_gmail_draft_send(self):
        src = "def f(s):\n    s.users().drafts().send(userId='me', body={}).execute()\n"
        assert ungoverned_email_sends(src) == ["f:2"]

    def test_the_guard_resolves_a_module_constant_send_url(self):
        bare = "URL = '/me/sendMail'\nasync def f(c):\n    await c.post(URL)\n"
        templ = "TAIL = '/me/messages/1/reply'\nasync def f(c):\n    await c.post(f'{u}{TAIL}')\n"
        safe = "URL = '/me/folders'\nasync def f(c):\n    await c.post(URL)\n"
        assert ungoverned_email_sends(bare) == ["f:3"] and ungoverned_email_sends(templ) == ["f:3"]
        assert ungoverned_email_sends(safe) == []

    def test_a_verdict_helper_called_via_self_or_an_imported_name_passes(self):
        via_self = (
            "class S:\n    async def g(self):\n        return await egress_governor.evaluate(platform='x')\n"
            "    async def f(self, c):\n        await self.g()\n        await c.post('/me/sendMail')\n"
        )
        imported = "from m import gate_it\nasync def f(c):\n    await gate_it()\n    await c.post('/me/sendMail')\n"
        assert ungoverned_email_sends(via_self) == []
        assert ungoverned_email_sends(imported, frozenset({"gate_it"})) == []
        assert ungoverned_email_sends(imported) == ["f:4"]  # an unknown helper is not a verdict
        unimported = "async def f(c):\n    await gate_it()\n    await c.post('/me/sendMail')\n"
        assert ungoverned_email_sends(unimported, frozenset({"gate_it"})) == ["f:3"]

    def test_every_backend_email_send_has_a_governor_verdict(self):
        sources = {}
        for path in sorted(_BACKEND.rglob("*.py")):
            rel = path.relative_to(_BACKEND).as_posix()
            if path.name.endswith("_test.py") or rel.startswith(("tests/", "code_analysis/")) or "venv" in rel:
                continue
            sources[rel] = path.read_text(encoding="utf-8")
        helpers = frozenset(
            name for text in sources.values() if "egress_governor" in text for name in governed_helper_names(text)
        )
        offenders = []
        for rel, text in sources.items():
            if any(m in text for m in _SEND_MARKERS):
                offenders += [f"{rel}:{o}" for o in ungoverned_email_sends(text, helpers)]
        assert not offenders, f"email send without an egress governor verdict ahead of it: {offenders}"
