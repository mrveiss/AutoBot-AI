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

Helper resolution: a bare-name call counts only for a same-module function, or a name
``from``-imported from a module that defines it; ``self.x`` / ``cls.x`` only for a method of
the same class. A helper counts only if its governor call is unconditional (not under an
``if`` / ``try`` / loop), and the same rule applies to the send function's own gate. Known limit:
a helper that only delegates to another helper is not followed.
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
_CONDITIONAL_STMTS = (
    ast.If,
    ast.Try,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Match,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
)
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


def _is_governor_call(sub: ast.AST) -> bool:
    """Whether *sub* is ``egress_governor.gate(...)`` / ``egress_governor.evaluate(...)``."""
    f = getattr(sub, "func", None)
    return (
        isinstance(sub, ast.Call)
        and isinstance(f, ast.Attribute)
        and f.attr in _GOVERNOR_CALLS
        and isinstance(f.value, ast.Name)
        and f.value.id == "egress_governor"
    )


def _is_helper_call(sub: ast.AST, names: set[str], methods: set[str]) -> bool:
    """Whether *sub* calls a governed bare-name function, or ``self.`` / ``cls.`` a governed method."""
    f = getattr(sub, "func", None)
    if not isinstance(sub, ast.Call):
        return False
    if isinstance(f, ast.Name):
        return f.id in names
    return (
        isinstance(f, ast.Attribute)
        and isinstance(f.value, ast.Name)
        and f.value.id in {"self", "cls"}
        and f.attr in methods
    )


def _eager_walk(node: ast.AST):
    """``ast.walk`` over code that always runs: skips short-circuit / ternary branches, lambdas and comprehensions."""
    yield node
    if isinstance(node, ast.BoolOp):
        children = node.values[:1]
    elif isinstance(node, ast.IfExp):
        children = [node.test]
    elif isinstance(node, ast.Lambda | ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp):
        children = []
    else:
        children = list(ast.iter_child_nodes(node))
    for child in children:
        yield from _eager_walk(child)


def _unconditional_nodes(body: list[ast.stmt]):
    """Nodes that run on every call of a function body: not under if/try/loops/match, a nested def or a short-circuit."""
    for stmt in body:
        if isinstance(stmt, ast.With | ast.AsyncWith):
            yield from _unconditional_nodes(stmt.body)
        elif not isinstance(stmt, _CONDITIONAL_STMTS):
            yield from _eager_walk(stmt)


def _gate_lines(func: ast.FunctionDef | ast.AsyncFunctionDef, names: set[str], methods: set[str]) -> list[int]:
    """Lines of awaited governor / governed-helper calls that run on every call of *func* (same rule as helpers).

    The governor and its helpers are coroutines: an un-awaited call never runs its decision or audit.
    """
    awaited = (n.value for n in _unconditional_nodes(func.body) if isinstance(n, ast.Await))
    return [c.lineno for c in awaited if _is_governor_call(c) or _is_helper_call(c, names, methods)]


def _is_governed_def(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether *func* awaits a governor call on every run (so calling it yields a verdict)."""
    awaited = (n.value for n in _unconditional_nodes(func.body) if isinstance(n, ast.Await))
    return any(_is_governor_call(c) for c in awaited)


def _smtp_call(value: ast.AST | None) -> bool:
    """Whether *value* constructs an ``smtplib`` / ``aiosmtplib`` client."""
    return isinstance(value, ast.Call) and any(
        isinstance(n, ast.Name) and n.id in _SMTP_MODULES for n in ast.walk(value.func)
    )


def _bind_key(target: ast.AST) -> str | None:
    """The bound name: ``x`` for a Name, the attribute for ``self.x``."""
    return target.id if isinstance(target, ast.Name) else getattr(target, "attr", None)


def _bound_clients(n: ast.AST) -> list[ast.AST]:
    """Targets of *n* bound to an SMTP client: Assign / AnnAssign / walrus / ``with as`` / tuple unpacking."""
    if isinstance(n, ast.Assign):
        out = [t for t in n.targets if _smtp_call(n.value)]
        for t in n.targets:
            if isinstance(t, ast.Tuple | ast.List) and isinstance(n.value, ast.Tuple | ast.List):
                out += [x for x, v in zip(t.elts, n.value.elts) if _smtp_call(v)]
        return out
    if isinstance(n, ast.AnnAssign | ast.NamedExpr):
        return [n.target] if _smtp_call(n.value) else []
    if isinstance(n, ast.withitem) and _smtp_call(n.context_expr) and n.optional_vars is not None:
        return [n.optional_vars]
    return []


def _smtp_clients(tree: ast.Module) -> set[str]:
    """Names (``x`` or ``self.x``) bound anywhere in the module to an ``smtplib`` / ``aiosmtplib`` client."""
    return {k for n in ast.walk(tree) for t in _bound_clients(n) if (k := _bind_key(t))}


def _uses_smtp(node: ast.AST) -> bool:
    """Whether *node* references an SMTP client module (``send_message`` alone is too common a name)."""
    return any(isinstance(n, ast.Name) and n.id in _SMTP_MODULES for n in ast.walk(node))


def _fstring_text(node: ast.JoinedStr, consts: dict[str, str]) -> str:
    """The f-string with each interpolation as ``x`` (or its module constant), so a URL template is matchable."""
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
    """Whether a URL is Graph ``sendMail``, a message ``send``/``reply``/``forward``, or a Teams messages post."""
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


def _is_client_send(call: ast.Call, smtp_module: bool, clients: frozenset[str] | set[str] = frozenset()) -> bool:
    """Whether *call* is a Gmail ``messages()/drafts().send``, or an SMTP ``sendmail`` / ``send_message``."""
    if not isinstance(call.func, ast.Attribute):
        return False
    inner = call.func.value
    gmail = (
        call.func.attr == "send" and isinstance(inner, ast.Call) and getattr(inner.func, "attr", "") in _GMAIL_SENDERS
    )
    receiver = inner.id if isinstance(inner, ast.Name) else getattr(inner, "attr", None)
    smtp = smtp_module or receiver in clients
    return gmail or call.func.attr == "sendmail" or (smtp and call.func.attr == "send_message")


def _is_send_node(sub: ast.AST, posts: bool, consts: dict[str, str]) -> bool:
    """Whether one AST node is a send URL (literal, f-string or module constant)."""
    if isinstance(sub, ast.Constant):
        return isinstance(sub.value, str) and _is_send_url(sub.value, posts)
    if isinstance(sub, ast.JoinedStr):
        return _is_send_url(_fstring_text(sub, consts), posts)
    return isinstance(sub, ast.Name) and sub.id in consts and _is_send_url(consts[sub.id], posts)


def _send_lines(node: ast.AST, consts: dict[str, str] | None = None, clients: set[str] | None = None) -> list[int]:
    """Line numbers where *node* reaches an email-send endpoint (*clients*: module-level SMTP client names)."""
    consts, clients = consts or {}, clients or set()
    smtp_module, posts = _uses_smtp(node), _posts(node)
    return [
        sub.lineno
        for sub in ast.walk(node)
        if _is_send_node(sub, posts, consts)
        or (isinstance(sub, ast.Call) and _is_client_send(sub, smtp_module, clients))
    ]


def governed_helper_names(source: str) -> set[str]:
    """Module-level functions in *source* with an unconditional governor call (what other modules may import)."""
    funcs = (n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef))
    return {f.name for f in funcs if _is_governed_def(f)}


def _imported_governed(tree: ast.Module, package: str, governed: dict[str, set[str]]) -> set[str]:
    """Local names bound by ``from <module> import name`` where <module> defines *name* as a governed helper."""
    found = set()
    for node in (n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)):
        parts = package.split(".")[: len(package.split(".")) - node.level + 1] if node.level else []
        module = ".".join(p for p in [*parts, node.module or ""] if p)
        found |= {a.asname or a.name for a in node.names if a.name in governed.get(module, ())}
    return found


def _class_methods(tree: ast.Module) -> dict[ast.AST, ast.ClassDef | None]:
    """Each function node in *tree* mapped to its directly enclosing class (None when not a method)."""
    owner = {n: None for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        owner.update({m: cls for m in cls.body if m in owner})
    return owner


def ungoverned_email_sends(source: str, governed: dict[str, set[str]] | None = None, package: str = "") -> list[str]:
    """Functions in *source* that send email with no governor verdict ahead of the send.

    ``governed`` maps a dotted module to its governed helper names; ``package`` is the dotted package
    of *source* (to resolve relative imports). An imported helper counts only if its defining module is in ``governed``.
    """
    tree = ast.parse(source)
    consts, owner, clients = _module_str_constants(tree), _class_methods(tree), _smtp_clients(tree)
    local = {f.name for f, c in owner.items() if c is None and _is_governed_def(f)}
    names = local | _imported_governed(tree, package, governed or {})
    offenders = []
    for func, cls in owner.items():
        methods = {m.name for m in cls.body if m in owner and _is_governed_def(m)} if cls else set()
        sends, gates = _send_lines(func, consts, clients), _gate_lines(func, names, methods)
        if sends and not (gates and min(gates) < min(sends)):
            offenders.append(f"{func.name}:{min(sends)}")
    return offenders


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
            "    async def f(self, c, t, ch):\n        await self.g()\n"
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
        first = "async def f(c, on):\n    await egress_governor.gate() and on\n    await c.post('/me/sendMail')\n"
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

    def test_walrus_and_tuple_unpacked_smtp_clients_are_flagged(self):
        walrus = "import smtplib\ndef f(m):\n    (srv := smtplib.SMTP('h'))\n    srv.send_message(m)\n"
        tup = "import smtplib\ndef f(m):\n    a, srv = 1, smtplib.SMTP('h')\n    srv.send_message(m)\n"
        other = "import smtplib\nsrv, a = smtplib.SMTP('h'), 1\ndef f(m):\n    a.send_message(m)\n"
        assert ungoverned_email_sends(walrus) == ["f:4"] and ungoverned_email_sends(tup) == ["f:4"]
        assert ungoverned_email_sends(other) == []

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
        assert ungoverned_email_sends(imported, {"m": {"gate_it"}}) == []
        assert ungoverned_email_sends(imported) == ["f:4"]  # an unknown helper is not a verdict
        unimported = "async def f(c):\n    await gate_it()\n    await c.post('/me/sendMail')\n"
        assert ungoverned_email_sends(unimported, {"m": {"gate_it"}}) == ["f:3"]

    def test_a_same_named_helper_from_a_module_that_does_not_gate_is_flagged(self):
        src = "from other import gate_it\nasync def f(c):\n    await gate_it()\n    await c.post('/me/sendMail')\n"
        assert ungoverned_email_sends(src, {"m": {"gate_it"}, "other": set()}) == ["f:4"]
        assert ungoverned_email_sends(src, {"pkg.other": {"gate_it"}}) == ["f:4"]  # right name, wrong module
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

    def test_every_backend_email_send_has_a_governor_verdict(self):
        sources = {}
        for path in sorted(_BACKEND.rglob("*.py")):
            rel = path.relative_to(_BACKEND).as_posix()
            if path.name.endswith("_test.py") or rel.startswith(("tests/", "code_analysis/")) or "venv" in rel:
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
