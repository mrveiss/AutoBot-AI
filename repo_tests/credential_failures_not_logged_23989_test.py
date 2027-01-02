# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failure while a password, a key or a token is handled is logged without the value it quotes (#23989).

Each handler is cut out of its file and run on its own with stand-ins for its neighbours, one of which fails with a
text that quotes the value. So the test needs neither backend installed, and what runs is the shipped code.
"""

from __future__ import annotations

import ast
import asyncio
import builtins
import copy
import errno
import inspect
import logging
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlsplit

import pytest
from fastapi import HTTPException, status
from repo_tests._paths import repo_root

from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.secret_redaction import LOG_MASK
from autobot_shared.security.failure_description import describe_failed_request, describe_failure, oauth_error_code
from autobot_shared.security.redaction import safe_log_text
from tools.lint import _parse_cache as parse_cache

VALUE = "hunter2-Correct-Horse"
_LOG = logging.getLogger("credential_failures_23989")
_REAL = {
    "HTTPException": HTTPException,
    "status": status,
    "fixed_refusal": fixed_refusal,
    "describe_failed_request": describe_failed_request,
    "describe_failure": describe_failure,
    "oauth_error_code": oauth_error_code,
    "safe_log_text": safe_log_text,
    "LOG_MASK": LOG_MASK,
    "logger": _LOG,
}


def _fails(*_args, **_kwargs):
    raise RuntimeError(f"could not process {VALUE!r}")


def _handler(path: str, name: str, stand_ins: dict):
    """The function *name* of *path*, without its decorators and annotations, over *stand_ins*."""
    tree = parse_cache.parse((repo_root() / path).read_text(encoding="utf-8"))
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef)
    found = [n for n in ast.walk(tree) if isinstance(n, kinds) and n.name == name][-1]  # a property's setter is last
    node = copy.deepcopy(found)  # the parsed tree is shared with the other guards
    node.decorator_list, node.returns = [], None
    for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
        arg.annotation = None
    awaited = {n.value.func.id for n in ast.walk(node) if isinstance(n, ast.Await) and hasattr(n.value.func, "id")}
    types = (h.type for h in ast.walk(node) if isinstance(h, ast.ExceptHandler) and h.type)
    caught = {n.id for t in types for n in ast.walk(t) if isinstance(n, ast.Name)}
    scope = {}
    for used in {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} - set(dir(builtins)):
        scope[used] = (
            type(used, (Exception,), {}) if used in caught else AsyncMock() if used in awaited else MagicMock()
        )
    scope.update({**_REAL, **stand_ins})
    exec(compile(ast.Module([node], []), path, "exec"), scope)  # nosec B102  # the repository's own source
    return scope[name], scope


_NODE = SimpleNamespace(
    node_id="n1",
    auth_method="password",
    ssh_password=VALUE,
    extra_data={"ssh_password": "x", "ssh_password_encrypted": 1},
)
_SERVICE = SimpleNamespace(create_credential=AsyncMock(side_effect=_fails))
_SLM = "autobot-slm-backend/"
_USER = {"sub": "admin-1"}
_AIOHTTP = SimpleNamespace(ClientError=RuntimeError, ClientTimeout=MagicMock())
_PROJECTS = "autobot-backend/integrations/project_management_integration.py"
_CONFIGURED = SimpleNamespace(
    base_url=f"https://user:{VALUE}@example.com/{VALUE}", username="u", api_key="k", token="t"
)


class _Refused(RuntimeError):
    """Telegram's refusal, which the service raises in place of the HTTP client's error."""

    def __init__(self, status_code: int = 0) -> None:
        super().__init__(f"HTTP {status_code}")


_CASES = {
    "password change": (
        "autobot-backend/api/auth.py",
        "change_password",
        {"_change_own_password": AsyncMock(side_effect=_fails), "resolve_human_user": AsyncMock(return_value={"u": 1})},
        (MagicMock(), MagicMock()),
    ),
    "SSH password, new node": (_SLM + "api/nodes.py", "_prepare_extra_data", {"encrypt_data": _fails}, (_NODE,)),
    "SSH password, changed node": (
        _SLM + "api/nodes.py",
        "_prepare_node_extra_data",
        {"encrypt_data": _fails},
        (_NODE,),
    ),
    "SSH password, deployment": (
        _SLM + "services/deployment.py",
        "_get_effective_password",
        {"decrypt_data": _fails},
        (MagicMock(), _NODE, None),
    ),
    "RDP": (
        _SLM + "api/rdp.py",
        "create_rdp_credential",
        {"rdp_credential_service": _SERVICE},
        ("n1", None, None, None),
    ),
    "VNC": (
        _SLM + "api/vnc.py",
        "create_vnc_credential",
        {"vnc_credential_service": _SERVICE},
        ("n1", None, None, None),
    ),
    "TLS": (
        _SLM + "api/tls.py",
        "create_tls_credential",
        {"get_tls_credential_service": lambda: _SERVICE},
        ("n1", None, None, None),
    ),
    "agent API key": (_SLM + "api/agents.py", "_decrypt_api_key", {"_get_fernet": _fails}, ("x",)),
    "certificate renewal": (
        _SLM + "api/tls.py",
        "_renewal_error",
        {"CertificateNotRenewable": KeyError},
        (RuntimeError(VALUE), "c1", "renew"),
    ),
    "VNC password in use": (
        _SLM + "api/vnc_proxy.py",
        "vnc_websocket_proxy",
        {"_authorize": AsyncMock(return_value=_USER), "_relay_to_node": AsyncMock(side_effect=_fails)},
        (SimpleNamespace(close=AsyncMock()), "c1"),
    ),
    "Telegram bot token in the address": (
        "autobot-backend/services/telegram_bot_service.py",
        "get_me",
        {"get_http_client": _fails, "TelegramRequestFailed": _Refused},
        (SimpleNamespace(bot_token=VALUE, base_url=VALUE),),
    ),
    **{
        f"configured {tool} address": (
            _PROJECTS,
            f"_{tool}_request",
            {"get_http_client": _fails, "aiohttp": _AIOHTTP},
            (SimpleNamespace(config=_CONFIGURED, logger=_LOG, _instance_host=False), "GET", "/boards"),
        )
        for tool in ("jira", "trello", "asana")
    },
    "Teams webhook address": (
        "autobot-backend/integrations/communication_integration.py",
        "_post_webhook",
        {"_vendor_request": _fails, "aiohttp": _AIOHTTP},
        (SimpleNamespace(webhook_url=VALUE, logger=_LOG), {}),
    ),
}


@pytest.mark.parametrize("case", _CASES)
def test_the_log_names_the_cause_and_not_the_value(case, caplog) -> None:
    path, name, stand_ins, args = _CASES[case]
    run, _scope = _handler(path, name, stand_ins)

    with caplog.at_level(logging.DEBUG, logger=_LOG.name):
        try:
            answer = run(*args)
            answer = asyncio.run(answer) if inspect.iscoroutine(answer) else answer
            assert VALUE not in str(answer)
        except (HTTPException, RuntimeError) as refused:
            assert VALUE not in str(getattr(refused, "detail", refused))

    assert "RuntimeError" in caplog.text
    assert VALUE not in caplog.text


@pytest.mark.parametrize("name", ["create_api_key", "update_api_key", "revoke_api_key"])
def test_a_refused_api_key_request_does_not_log_the_key(name, caplog) -> None:
    """The refusals are our own sentences, so they stay readable; a key named in one is masked all the same."""
    run, scope = _handler(
        _SLM + "api/api_keys.py", name, {"auth_service": SimpleNamespace(get_user_by_username=AsyncMock())}
    )
    refusal = scope["APIKeyServiceError"](f"refused api_key={VALUE}")
    methods = {f"{verb}_key": AsyncMock(side_effect=refusal) for verb in ("create", "update", "revoke")}
    scope["APIKeyService"].return_value = SimpleNamespace(**methods)
    first = (MagicMock(),) if name == "create_api_key" else ("k1", MagicMock()) if name == "update_api_key" else ("k1",)

    with caplog.at_level(logging.DEBUG, logger=_LOG.name), pytest.raises(HTTPException) as answer:
        asyncio.run(run(*first, _USER, None))

    assert answer.value.status_code == 400 and VALUE not in str(answer.value.detail)
    assert "refused" in caplog.text and VALUE not in caplog.text


def _answering(status_code: int, body: str):
    """An HTTP client whose every request is answered with *status_code* and *body*."""
    parsed = {"ok": True, "result": {"id": 7}}
    response = MagicMock(status=status_code, text=AsyncMock(return_value=body), json=AsyncMock(return_value=parsed))
    answered = MagicMock(__aenter__=AsyncMock(return_value=response), __aexit__=AsyncMock(return_value=False))
    client = SimpleNamespace(post=AsyncMock(return_value=answered), tracked_request=MagicMock(return_value=answered))
    return lambda: client


def test_a_refused_code_exchange_logs_the_error_code_and_not_the_answer(caplog) -> None:
    body = f'{{"error": "invalid_client", "error_description": "secret {VALUE} is wrong, not an invalid_grant"}}'
    path = "autobot-backend/security/enterprise/sso_integration.py"
    run, _scope = _handler(path, "_exchange_oauth_code", {"get_http_client": _answering(401, body)})

    with caplog.at_level(logging.DEBUG, logger=_LOG.name):
        asyncio.run(run(SimpleNamespace(config=MagicMock()), MagicMock(), VALUE, "https://example.com"))

    assert "401 invalid_client" in caplog.text and "invalid_grant" not in caplog.text and VALUE not in caplog.text


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ('{"error": "unsupported_grant_type"}', "unsupported_grant_type"),
        (f'{{"error": "{VALUE}"}}', None),
        ('{"error": ["invalid_client"]}', None),
        ('{"error_description": "invalid_client"}', None),
        ('["invalid_client"]', None),
        ("<h1>invalid_client</h1>", None),
        ("", None),
    ],
)
def test_only_a_standard_code_in_the_field_error_is_reported(answer, code) -> None:
    assert oauth_error_code(answer) == code


def test_the_text_of_a_type_error_stays_on_one_line_and_is_masked() -> None:
    described = describe_failure(TypeError(f"unexpected\nargument api_key={VALUE}"))
    assert described.startswith("TypeError: unexpected") and "\n" not in described and VALUE not in described


_CHAT = SimpleNamespace(base_url="https://example.com/bot", _egress_denied=AsyncMock(return_value=None))
_HOOK = "hook-with-a-token"
_REFUSED_CALLS = {
    "send_message": ("c1", "hi"),
    "set_webhook": (f"https://example.com/{_HOOK}", "sent-with-the-request"),
    "get_webhook_info": (),
    "get_file": ("f1",),
    "download_file": ("a/b",),
    "send_photo": ("c1", "p1"),
    "send_document": ("c1", "d1"),
}


@pytest.mark.parametrize("name", _REFUSED_CALLS)
def test_a_refused_telegram_request_logs_the_answer_without_the_credentials(name, caplog) -> None:
    path = "autobot-backend/services/telegram_bot_service.py"
    client = _answering(400, f"Bad Request\nfor bot{VALUE} with sent-with-the-request to https://example.com/{_HOOK}")
    names = {"get_http_client": client, "TelegramRequestFailed": _Refused}
    refuse, _scope = _handler(path, "_refused", names)
    run, _scope = _handler(path, name, names)
    service = SimpleNamespace(**vars(_CHAT), bot_token=VALUE)
    service._refused = lambda *args: refuse(service, *args)
    secret_too = name == "set_webhook"  # only this request carries the webhook's secret and address

    with caplog.at_level(logging.DEBUG, logger=_LOG.name), pytest.raises(_Refused) as raised:
        asyncio.run(run(service, *_REFUSED_CALLS[name]))

    assert "400" in caplog.text and "Bad Request" in caplog.text and VALUE not in caplog.text + str(raised.value)
    assert ("sent-with-the-request" in caplog.text) != secret_too and (_HOOK in caplog.text) != secret_too
    assert len(caplog.records) == 1 and "\n" not in caplog.records[0].getMessage()


def _constant(path: str, name: str):
    """The literal that *path* gives the module's constant *name*."""
    tree = parse_cache.parse((repo_root() / path).read_text(encoding="utf-8"))
    (value,) = [n.value for n in tree.body if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == name]
    return ast.literal_eval(value)


@pytest.mark.parametrize(
    ("status_code", "account"), [(200, {"id": 7}), (401, None), (404, None), (429, _Refused), (503, _Refused)]
)
def test_only_a_refused_token_is_called_wrong(status_code, account) -> None:
    """A limit or an outage says nothing about the token, so it is not answered like a wrong one."""
    path = "autobot-backend/services/telegram_bot_service.py"
    names = {"get_http_client": _answering(status_code, "no"), "TelegramRequestFailed": _Refused}
    run, _scope = _handler(path, "get_me", {**names, "_TOKEN_REFUSED": _constant(path, "_TOKEN_REFUSED")})
    service = SimpleNamespace(bot_token=VALUE, base_url=VALUE, _refused=AsyncMock(return_value=_Refused(status_code)))

    if account is _Refused:
        with pytest.raises(_Refused):
            asyncio.run(run(service))
    else:
        assert asyncio.run(run(service)) == account


def test_a_webhook_that_was_set_is_logged_by_its_host(caplog) -> None:
    path = "autobot-backend/services/telegram_bot_service.py"
    run, _scope = _handler(path, "set_webhook", {"get_http_client": _answering(200, ""), "urlsplit": urlsplit})

    with caplog.at_level(logging.DEBUG, logger=_LOG.name):
        asyncio.run(run(SimpleNamespace(bot_token="t", base_url="b"), f"https://hook.example.com/{VALUE}", "s"))

    (record,) = caplog.records
    assert record.getMessage() == "Set the Telegram webhook to host hook.example.com"


class _Wrapped(Exception):
    """As ``aiohttp`` hands on the error of the call beneath."""

    def __init__(self, os_error: OSError) -> None:
        super().__init__(VALUE)
        self.os_error = os_error


_TLS = ssl.SSLError(1, VALUE)
_TLS.reason = "CERTIFICATE_VERIFY_FAILED"


@pytest.mark.parametrize(
    ("failure", "described"),
    [
        (OSError(errno.ECONNREFUSED, VALUE), "ConnectionRefusedError (ECONNREFUSED)"),
        (_Wrapped(OSError(errno.EHOSTUNREACH, VALUE)), "_Wrapped (EHOSTUNREACH)"),
        (_Wrapped(_TLS), "_Wrapped (CERTIFICATE_VERIFY_FAILED)"),
        (ssl.SSLError(1, VALUE), "SSLError"),
        (OSError(VALUE), "OSError"),
        (ValueError(VALUE), "ValueError"),
    ],
)
def test_a_failed_system_call_is_described_by_the_name_of_its_reason(failure, described) -> None:
    assert describe_failure(failure) == described


@pytest.mark.parametrize(
    ("address", "host"),
    [
        (f"https://user:{VALUE}@api.example.com:8443/bot{VALUE}?key={VALUE}", "api.example.com:8443"),
        (f"https://user:{VALUE}/more@api.example.com/x", "unknown host"),
        (f"https://{VALUE}#more@api.example.com", "unknown host"),
        ("https://api.example.com/users/@me", "api.example.com"),
        (f"https://api.example.com:{VALUE}/x", "unknown host"),
        (f"no address {VALUE}", "unknown host"),
        (f"https://[{VALUE}", "unknown host"),
    ],
)
def test_a_failed_request_is_described_by_its_host(address, host) -> None:
    assert describe_failed_request("GET", address, ValueError(VALUE)) == f"GET {host}: ValueError"


def test_a_refused_webhook_logs_the_host_and_the_status_only() -> None:
    path = "autobot-backend/services/notification_service.py"
    tree = parse_cache.parse((repo_root() / path).read_text(encoding="utf-8"))
    sender = next(n for n in ast.walk(tree) if getattr(n, "name", "") == "_send_webhook")
    assert not [n for n in ast.walk(sender) if isinstance(n, ast.Attribute) and n.attr in ("text", "read")]


def test_a_refused_telegram_request_does_not_name_the_address() -> None:
    path = "autobot-backend/services/telegram_bot_service.py"
    tree = parse_cache.parse((repo_root() / path).read_text(encoding="utf-8"))
    raised = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "raise_for_status"]
    assert not raised, "the HTTP client's own error quotes the address, which holds the bot token"
