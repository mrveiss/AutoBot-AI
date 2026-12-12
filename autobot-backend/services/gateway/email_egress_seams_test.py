# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Email and Teams Graph sends cross the egress governor (#21867, #22470; extends the #14270 seam tests).

``live_egress_seams_test`` is at the file-size ceiling, so the email seams live in this
sibling. Behaviour tests drive the producer with the governor denying and assert nothing
reaches the mail transport; the guard fails when any backend module reaches an email-send
endpoint (Graph ``sendMail``, Gmail ``messages().send``, SMTP ``sendmail`` / ``send_message``)
or a Teams Graph chat/channel message post from a function with no governor verdict ahead of
the send.

The guard itself lives in ``email_egress_guard`` (its rules are documented there).
"""

import ast
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.testfile_names import is_test_filename
from services.gateway.egress_governor import EgressVerdict, mask_email
from services.gateway.email_egress_guard import (
    governed_helper_names,
    ungoverned_email_sends,
)

_BACKEND = Path(__file__).resolve().parents[2]
_SEND_MARKERS = (
    "sendMail",
    "messages()",
    "drafts()",
    "sendmail",
    "smtplib",
    "aiosmtplib",
    "/messages",
    "/send",
)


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

    yield module

    # monkeypatch does not track this import, so remove it during teardown.
    sys.modules.pop("operator_dashboard.gmail_service", None)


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
        [
            ("send_message", ("a@example.com", "s", "b")),
            ("send_reply", ("t1", "a@example.com", "s", "b")),
        ],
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
    async def test_a_denied_send_does_no_credential_load_or_mime_build(self, gmail_service_module):
        svc = gmail_service_module.GmailService.__new__(gmail_service_module.GmailService)
        cls = gmail_service_module.GmailService
        target = "operator_dashboard.gmail_service.egress_governor.evaluate"
        with (
            patch.object(cls, "_get_service") as get_service,
            patch.object(cls, "_build_payload") as build_payload,
            patch(target, new=AsyncMock(side_effect=_deny)),
        ):
            result = await svc.send_message("a@example.com", "s", "b")

        get_service.assert_not_called()
        build_payload.assert_not_called()
        assert result["error"] == "egress_denied"

    @pytest.mark.asyncio
    async def test_an_allowed_send_is_unchanged(self, gmail_service_module):
        svc = self._service(gmail_service_module)
        with patch(
            "operator_dashboard.gmail_service.egress_governor.evaluate",
            new=AsyncMock(side_effect=_allow),
        ):
            result = await svc.send_message("a@example.com", "s", "b")

        assert result == {"id": "m1"}
        svc._service.users().messages().send.assert_called_once()


_GUARD_RELPATH = "services/gateway/email_egress_guard.py"
_FORBIDDEN_IMPORTS = {"smtplib", "aiosmtplib", "httpx", "requests", "aiohttp"}
_FORBIDDEN_CALLS = {"post", "send", "sendmail", "request"}


def test_the_guard_module_the_sweep_skips_contains_no_send_seam():
    """The sweep skips only the guard's exact relpath, so no real transport may live in it."""
    tree = ast.parse((_BACKEND / _GUARD_RELPATH).read_text(encoding="utf-8"))
    imported = {
        (a.name if isinstance(n, ast.Import) else n.module or "").split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.Import | ast.ImportFrom)
        for a in (n.names if isinstance(n, ast.Import) else [n])
    }
    called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not imported & _FORBIDDEN_IMPORTS and not called & _FORBIDDEN_CALLS


def _dotted(rel: str) -> str:
    """The dotted module path of a backend-relative file path (``a/b/__init__.py`` is ``a.b``)."""
    return rel.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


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
            "    async def f(self, c, t, ch):\n        v = await self.g()\n        if v:\n            return v\n"
            "        await c.post(f'{u}/teams/{t}/channels/{ch}/messages')\n"
        )
        assert ungoverned_email_sends(src) == []

    def test_the_guard_flags_an_ungoverned_gmail_and_smtp_send(self):
        gmail = "def f(s):\n    s.users().messages().send(userId='me', body={}).execute()\n"
        smtp = "import smtplib\ndef f(m):\n    srv = smtplib.SMTP()\n    srv.send_message(m)\n"
        assert ungoverned_email_sends(gmail) == ["f:2"] and ungoverned_email_sends(smtp) == ["f:4"]

    def test_an_unawaited_governor_call_does_not_count(self):
        src = "async def f(c):\n    egress_governor.evaluate(platform='x')\n    await c.post('/me/sendMail')\n"
        assert ungoverned_email_sends(src) == ["f:3"]

    def test_a_short_circuited_governor_call_does_not_count(self):
        src = "async def f(c, on):\n    on and await egress_governor.evaluate(platform='x')\n    await c.post('/me/sendMail')\n"
        tern = "async def f(c, on):\n    await (egress_governor.gate() if on else None)\n    await c.post('/me/sendMail')\n"
        first = (
            "async def f(c, on):\n    v = await egress_governor.gate() and on\n    if not v:\n        return\n"
            "    await c.post('/me/sendMail')\n"
        )
        assert ungoverned_email_sends(src) == ["f:3"] and ungoverned_email_sends(tern) == ["f:3"]
        assert ungoverned_email_sends(first) == []

    def test_a_module_level_smtp_client_send_is_flagged(self):
        src = "import smtplib\nsmtp = smtplib.SMTP('h')\ndef f(m):\n    smtp.send_message(m)\n"
        attr = "import smtplib\nclass S:\n    def __init__(self):\n        self.c = smtplib.SMTP('h')\n    def f(self, m):\n        self.c.send_message(m)\n"
        other = "import smtplib\nsmtp = smtplib.SMTP('h')\ndef f(chat, m):\n    chat.send_message(m)\n"
        assert ungoverned_email_sends(src) == ["f:4"] and ungoverned_email_sends(attr) == ["f:6"]
        assert ungoverned_email_sends(other) == []

    def test_a_gate_inside_a_comprehension_does_not_count(self):
        lst = "async def f(c):\n    [await egress_governor.gate() for _ in ()]\n    await c.post('/me/sendMail')\n"
        gen = "async def f(c):\n    (await egress_governor.gate() for _ in ())\n    await c.post('/me/sendMail')\n"
        assert ungoverned_email_sends(lst) == ["f:3"] and ungoverned_email_sends(gen) == ["f:3"]

    @pytest.mark.parametrize(
        "bind",
        [
            "(srv := smtplib.SMTP('h'))",
            "a, srv = 1, smtplib.SMTP('h')",
            "srv, a = smtplib.SMTP('h'), 1",
            "*a, srv = 1, 2, smtplib.SMTP('h')",
            "a, srv = *xs, smtplib.SMTP('h')",
            "a, *b = smtplib.SMTP('h'), 1, 2",
            "(a, b), srv = (1, 2), smtplib.SMTP('h')",
            "(a, srv), b = (1, smtplib.SMTP('h')), 2",
            "a, srv = *xs, smtplib.SMTP('h'), *ys",
            "tag, (srv, marker), tail = *prefix, (smtplib.SMTP('h'), 1), *suffix",
        ],
    )
    def test_a_module_level_walrus_or_unpacked_smtp_client_is_flagged(self, bind):
        name = "a" if bind.startswith("a, *b") else "srv"
        src = f"import smtplib\n{bind}\ndef f(m):\n    {name}.send_message(m)\n"
        assert ungoverned_email_sends(src) == ["f:4"]

    @pytest.mark.parametrize(
        "bind",
        [
            "srv, a = smtplib.SMTP('h'), 1",
            "a, srv = *xs, smtplib.SMTP('h')",
            "*a, srv = 1, 2, smtplib.SMTP('h')",
            "(srv, b), a = (smtplib.SMTP('h'), 2), 1",
        ],
    )
    def test_an_unpacked_name_not_paired_with_the_client_is_not_flagged(self, bind):
        src = f"import smtplib\n{bind}\ndef f(m):\n    a.send_message(m)\n"
        assert ungoverned_email_sends(src) == []

    def test_an_unpairable_unpacking_binds_every_name_conservatively(self):
        for name in ("a", "srv"):
            src = f"import smtplib\na, srv = *xs, smtplib.SMTP('h'), *ys\ndef f(m):\n    {name}.send_message(m)\n"
            assert ungoverned_email_sends(src) == ["f:4"]

    @pytest.mark.parametrize(
        "head, ctor",
        [
            ("from smtplib import SMTP", "SMTP"),
            ("from smtplib import SMTP_SSL as Client", "Client"),
            ("import smtplib as s", "s.SMTP"),
            ("import aiosmtplib as aio", "aio.SMTP"),
        ],
    )
    def test_an_aliased_smtp_client_send_is_flagged(self, head, ctor):
        inline = f"{head}\ndef f(m):\n    c = {ctor}('h')\n    c.send_message(m)\n"
        module = f"{head}\nsrv = {ctor}('h')\ndef f(m):\n    srv.send_message(m)\n"
        other = f"{head}\nsrv = {ctor}('h')\ndef f(chat, m):\n    chat.send_message(m)\n"
        assert ungoverned_email_sends(inline) == ["f:4"] and ungoverned_email_sends(module) == ["f:4"]
        assert ungoverned_email_sends(other) == []

    def test_a_governor_call_after_the_send_does_not_count(self):
        src = "async def f(c):\n    await c.post('/sendMail')\n    await egress_governor.gate(platform='x')\n"
        assert ungoverned_email_sends(src) == ["f:2"]

    def test_a_verdict_ahead_of_the_send_passes_directly_or_through_a_helper(self):
        direct = (
            "async def f(c):\n    v = await egress_governor.gate(platform='x')\n    if not v.allowed:\n        return\n"
            "    await c.post('/sendMail')\n"
        )
        helper = (
            "class S:\n    async def g(self):\n        return await egress_governor.gate(platform='x')\n"
            "    async def f(self, s):\n        d = await self.g()\n        if d is not None:\n            return d\n"
            "        s.users().messages().send()\n"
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
            "    async def f(self, c):\n        d = await self.g()\n        if d:\n            return d\n"
            "        await c.post('/me/sendMail')\n"
        )
        imported = (
            "from m import gate_it\nasync def f(c):\n    v = await gate_it()\n    if v:\n        return v\n"
            "    await c.post('/me/sendMail')\n"
        )
        assert ungoverned_email_sends(via_self) == []
        assert ungoverned_email_sends(imported, {"m": {"gate_it"}}) == []
        assert ungoverned_email_sends(imported) == ["f:6"]  # an unknown helper is not a verdict
        unimported = "async def f(c):\n    await gate_it()\n    await c.post('/me/sendMail')\n"
        assert ungoverned_email_sends(unimported, {"m": {"gate_it"}}) == ["f:3"]

    def test_a_same_named_helper_from_a_module_that_does_not_gate_is_flagged(self):
        src = (
            "from other import gate_it\nasync def f(c):\n    v = await gate_it()\n    if v:\n        return v\n"
            "    await c.post('/me/sendMail')\n"
        )
        assert ungoverned_email_sends(src, {"m": {"gate_it"}, "other": set()}) == ["f:6"]
        assert ungoverned_email_sends(src, {"pkg.other": {"gate_it"}}) == ["f:6"]  # right name, wrong module
        relative = src.replace("from other", "from .other")
        assert ungoverned_email_sends(relative, {"pkg.other": {"gate_it"}}, package="pkg") == []

    def test_a_governed_name_on_a_non_self_object_is_flagged(self):
        src = (
            "class S:\n    async def g(self):\n        return await egress_governor.gate(platform='x')\n"
            "    async def f(self, other, c):\n        await other.g()\n        await c.post('/me/sendMail')\n"
        )
        assert ungoverned_email_sends(src) == ["f:6"]

    def test_a_helper_with_only_a_conditional_governor_call_is_not_governed(self):
        src = (
            "async def g(x):\n    if x:\n        await egress_governor.gate(platform='x')\n"
            "async def f(c):\n    await g(0)\n    await c.post('/me/sendMail')\n"
        )
        assert ungoverned_email_sends(src) == ["f:6"]

    def test_a_send_whose_only_gate_is_conditional_is_flagged(self):
        src = (
            "async def f(c, x):\n    if x:\n        await egress_governor.gate(platform='x')\n"
            "    await c.post('/me/sendMail')\n"
        )
        helper = (
            "async def g():\n    return await egress_governor.gate(platform='x')\n"
            "async def f(c, x):\n    try:\n        await g()\n    finally:\n        pass\n"
            "    await c.post('/me/sendMail')\n"
        )
        assert ungoverned_email_sends(src) == ["f:4"] and ungoverned_email_sends(helper) == ["f:8"]

    def test_a_parameter_or_local_binding_shadowing_a_governed_import_does_not_count(
        self,
    ):
        gate = "    v = await gate_it()\n    if v:\n        return v\n    await c.post('/me/sendMail')\n"
        param = "from m import gate_it\nasync def f(c, gate_it):\n" + gate
        local = "from m import gate_it\nasync def f(c, o):\n    gate_it = o\n" + gate
        control = "from m import gate_it\nasync def f(c):\n" + gate
        governed = {"m": {"gate_it"}}
        assert ungoverned_email_sends(param, governed) == ["f:6"] and ungoverned_email_sends(local, governed) == ["f:7"]
        assert ungoverned_email_sends(control, governed) == []

    def test_a_helper_that_can_return_before_its_governor_call_is_not_governed(self):
        use = "async def f(c):\n    v = await g(1)\n    if v:\n        return v\n    await c.post('/me/sendMail')\n"
        early = "async def g(skip):\n    if skip:\n        return None\n    return await egress_governor.gate()\n"
        direct = "async def g(skip):\n    return await egress_governor.gate()\n"
        assert ungoverned_email_sends(early + use) == ["f:9"] and ungoverned_email_sends(direct + use) == []

    def test_smtp_client_attributes_stay_under_their_own_class(self):
        src = (
            "import smtplib\nclass Mailer:\n    def __init__(self):\n        self.client = smtplib.SMTP('h')\n"
            "    def f(self, m):\n        self.client.send_message(m)\n"
            "class Chat:\n    def __init__(self, c):\n        self.client = c\n"
            "    def g(self, m):\n        self.client.send_message(m)\n"
        )
        assert ungoverned_email_sends(src) == ["f:6"]

    def test_a_gmail_send_through_a_local_resource_variable_is_flagged(self):
        for resource in ("messages", "drafts"):
            src = f"def f(s):\n    r = s.users().{resource}()\n    r.send(userId='me', body={{}}).execute()\n"
            assert ungoverned_email_sends(src) == ["f:3"]
        other = "def f(s):\n    room = s.room()\n    room.send('x')\n"
        assert ungoverned_email_sends(other) == []

    def test_a_teams_url_counts_only_for_the_request_that_posts_it(self):
        read_then_post = "async def f(c, t, ch):\n    await c.get(f'{u}/teams/{t}/channels/{ch}/messages')\n    await c.post(f'{u}/hooks')\n"
        via_variable = "async def f(c, t, ch):\n    url = f'{u}/teams/{t}/channels/{ch}/messages'\n    await c.request('POST', url)\n"
        assert ungoverned_email_sends(read_then_post) == []
        assert ungoverned_email_sends(via_variable) == ["f:2"]

    def test_a_sender_must_act_on_the_verdict_before_the_send(self):
        post = "    await c.post('/me/sendMail')\n"
        discarded = "async def f(c):\n    await egress_governor.gate(platform='x')\n" + post
        untested = "async def f(c):\n    v = await egress_governor.gate(platform='x')\n" + post
        no_stop = "async def f(c):\n    v = await egress_governor.gate()\n    if v:\n        log()\n" + post
        stops = (
            "async def f(c):\n    v = await egress_governor.gate()\n    if not v:\n        raise RuntimeError\n" + post
        )
        assert ungoverned_email_sends(discarded) == ["f:3"] and ungoverned_email_sends(untested) == ["f:3"]
        assert ungoverned_email_sends(no_stop) == ["f:5"] and ungoverned_email_sends(stops) == []

    def test_every_backend_email_send_has_a_governor_verdict(self):
        sources = {}
        for path in sorted(_BACKEND.rglob("*.py")):
            rel = path.relative_to(_BACKEND).as_posix()
            if (
                is_test_filename(path.name, include_js=False)  # #21078: the one test-name rule
                or rel == _GUARD_RELPATH
                or rel.startswith(("tests/", "code_analysis/"))
                or "venv" in rel
            ):
                continue
            sources[rel] = path.read_text(encoding="utf-8")
        governed = {
            _dotted(rel): governed_helper_names(text) for rel, text in sources.items() if "egress_governor" in text
        }
        offenders = []
        for rel, text in sources.items():
            if any(m in text for m in _SEND_MARKERS):
                package = _dotted(rel) if rel.endswith("__init__.py") else _dotted(rel).rpartition(".")[0]
                offenders += [f"{rel}:{o}" for o in ungoverned_email_sends(text, governed, package)]
        assert not offenders, f"email send without an egress governor verdict ahead of it: {offenders}"
