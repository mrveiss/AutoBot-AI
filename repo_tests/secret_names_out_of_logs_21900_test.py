# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A secret's name or a raw exception never reaches a log, an HTTP detail or an error list (#21900).

**What is read.** Every tracked non-test ``.py`` file of the two backends and ``autobot_shared`` whose file name
says secret, credential or vault (Alembic versions excepted), and the files of ``_ALSO_READ``. In each, three sinks:
the arguments of a log call (``log_once`` and ``extra=`` too), an ``HTTPException`` detail, and what is appended to an
``errors`` list.

**What is refused.** An identifier, attribute or string subscript that holds a secret's name (``name``, ``data.key``,
``row["name"]``, a key file's path), and an ``except ... as NAME`` exception passed whole. A redactor does not make a
name safe (it masks values), so a wrapped name is still refused; ``type(exc).__name__``, ``describe_failure(exc)``
and, for a class listed with its reason (``_OWN_TEXTS``, ``_SAFE_TEXTS_HERE``), ``safe_log_text(exc)`` pass.
``exc_info``, ``logger.exception`` and ``format_exc()`` print the exception text, so they are refused too. A slice or a
string method does not change that: ``name[:8]`` and ``str(exc).strip()`` are refused. An argument annotated with a
class named like an exception (``_EXCEPTION_NAMES``), or an annotated one called ``exc``, counts as a caught one. So
does a variable that a handler gives the exception's text (``message = str(exc)``), as far as the handler goes. The
order of the lines is not followed: such a variable counts also where it holds another text.

**The boundary, declared.** Not seen: a file whose name says none of the three words, except the parts in
``_ALSO_READ``; a name held under another identifier; an exception's text that is logged after its handler has ended, or
that went through an attribute or a container; an exception passed in without an annotation, or under another
name with a class not named like one; an answer of another service that is not an exception; an attribute of an
exception (``refusal.reason``) or a value a helper computed from one; the text of a raised exception; a response built
without ``HTTPException``; the ``names`` a helper is handed; a subclass whose texts say more than those of its listed
class. There is no baseline: a site is fixed, or listed in ``ALLOWED`` with its exact count and the reason its text is
not a stored secret's name. A second site of an allowed expression fails, and so does an entry whose site is gone.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path
from typing import Iterator, Mapping

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared")
_FILE = re.compile(r"secret|credential|vault", re.IGNORECASE)
#: Files that hold a secret's value or name although their file name does not say so (#21900 review).
#: A file maps to the functions and classes that are read; an empty tuple reads all of it.
_ALSO_READ: dict[str, tuple[str, ...]] = {
    "autobot-backend/api/nl_database.py": (),
    "autobot-slm-backend/user_management/services/sso_rotation.py": (),
    "autobot-backend/api/codebase_analytics/endpoints/sources.py": ("_resolve_token",),
    "autobot-backend/api/collaboration.py": ("share_secret_with_session",),
    "autobot-backend/api/knowledge_connectors.py": (
        "_cfg_with_credentials",
        "_oauth_full_config",
        "delete_connector",
    ),
    "autobot-backend/services/trigger_service.py": ("_get_webhook_secret",),
    "autobot-backend/slash_command_handler.py": (
        "SecretsCommand",
        "SecretsAddSubcommand",
        "SecretsTransferSubcommand",
    ),
    # Files that handle a password, a token, a key or a certificate (#23989).
    "autobot-backend/api/auth.py": ("revoke_rs256_token", "change_password", "check_authentication"),
    "autobot-backend/api/infrastructure.py": ("_load_secrets_hosts",),
    "autobot-backend/api/knowledge_connector_oauth.py": ("oauth_callback",),
    "autobot-backend/api/run_jwt_router.py": ("refresh_run_jwt_endpoint",),
    "autobot-backend/api/ws_security.py": ("_resolve_ws_device_credential", "authenticate_ws_admin", "_allowed"),
    "autobot-backend/auth_revocation.py": (
        "reject_if_revoked_by_password_change",
        "revoked_by_password_change_for_introspection",
    ),
    "autobot-backend/chat_history/base.py": ("_init_encryption",),
    "autobot-backend/chat_history/security.py": (
        "_encrypt_data",
        "_decrypt_data",
    ),
    "autobot-backend/initialization/lifespan.py": ("_init_secrets_store",),
    "autobot-backend/llc/sync/outbound_sync.py": ("_sync",),
    "autobot-backend/llm_shared/providers/bootstrap.py": ("_register_cloud_providers", "_register_bedrock"),
    "autobot-backend/mcp_server/autobot_server.py": ("_validate_redis_token",),
    "autobot-backend/models/mobile_device.py": ("device_token",),
    "autobot-backend/pki/generator.py": ("get_certificate_status",),
    "autobot-backend/push_notifications/mobile_push.py": (
        "_send_apns",
        "_send_fcm",
        "send_push_to_user",
        "_get_target_devices",
    ),
    "autobot-backend/security/enterprise/compliance_manager.py": (
        "_get_encryption_key",
        "_store_encrypted_event",
    ),
    "autobot-backend/services/run_jwt.py": ("_extract_revoke_claims",),
    "autobot-backend/services/telegram_bot_service.py": ("seal_telegram_config", "TelegramBotService"),
    "autobot-backend/services/telegram_polling.py": ("_service_or_none", "_run"),
    "autobot-slm-backend/api/agents.py": ("_decrypt_api_key",),
    "autobot-slm-backend/api/api_keys.py": (
        "create_api_key",
        "update_api_key",
        "revoke_api_key",
    ),
    "autobot-slm-backend/api/nodes.py": (
        "_prepare_extra_data",
        "_prepare_node_extra_data",
        "renew_node_certificate",
        "deploy_node_certificate",
        "test_connection",
    ),
    "autobot-slm-backend/api/rdp.py": ("create_rdp_credential",),
    "autobot-slm-backend/api/tls.py": (
        "create_tls_credential",
        "renew_tls_certificate",
        "rotate_tls_certificate",
        "_renewal_error",
        "enable_tls_on_services",
        "_deploy_certificate_to_node",
    ),
    "autobot-slm-backend/api/vnc.py": ("create_vnc_credential",),
    "autobot-slm-backend/api/vnc_proxy.py": ("vnc_websocket_proxy",),
    "autobot-slm-backend/middleware/api_key_allow_list.py": ("_accepts",),
    "autobot-slm-backend/services/a2a_card_fetcher.py": ("_build_external_agent_headers",),
    "autobot-slm-backend/services/admin_password_sync.py": ("sync_admin_password_at_startup",),
    "autobot-slm-backend/services/api_key_audit.py": ("audit_key_request",),
    "autobot-slm-backend/services/deployment.py": (
        "_get_ssh_credentials",
        "_get_effective_password",
        "_run_deployment",
        "enroll_node",
    ),
    "autobot-slm-backend/services/hf_token_validator.py": ("probe_hf_token",),
    "autobot-slm-backend/services/jwks_verifier.py": ("verify_authority_token",),
    "autobot-slm-backend/services/oidc_token_cache.py": (
        "_redis_or_none",
        "get_cached_claims",
        "cache_claims",
        "invalidate_token_cache",
    ),
    "autobot-slm-backend/services/vnc_proxy_target.py": ("resolve_vnc_proxy_target",),
    "autobot-backend/a2a/peer_identity.py": ("_decode_jwt_sub",),
    "autobot-backend/api/integration_communication.py": ("send_webhook_message",),
    "autobot-backend/api/openai_compat.py": ("_get_user",),
    "autobot-backend/api/telegram_bot.py": (
        "telegram_webhook",
        "configure_telegram_bot",
        "_save_configuration",
        "_confirmed_bot_id",
        "_switch_ingest",
        "get_telegram_config",
        "send_telegram_response",
    ),
    "autobot-backend/api/telegram_bot_save.py": (),
    "autobot-backend/api/terminal.py": ("create_terminal_session", "delete_terminal_session", "setup_ssh_keys"),
    "autobot-backend/auth_middleware.py": ("_get_rs256_keypair",),
    "autobot-backend/integrations/communication_integration.py": ("_post_webhook",),
    "autobot-backend/integrations/project_management_integration.py": (
        "test_connection",
        "execute_action",
        "_jira_request",
        "_trello_request",
        "_asana_request",
    ),
    "autobot-backend/security/enterprise/sso_integration.py": (
        "_initiate_saml_auth",
        "_initiate_oauth_auth",
        "_handle_oauth_callback",
        "_exchange_oauth_code",
        "_get_oauth_user_info",
        "authenticate_ldap",
    ),
    "autobot-backend/services/heartbeat_scheduler.py": ("_start_run", "_finalize_run"),
    "autobot-backend/services/mcp_bridge_workers/worker_entrypoint.py": ("_handle_request",),
    "autobot-backend/services/notification_service.py": (
        "send",
        "_send_email",
        "_send_webhook",
        "_send_telegram",
    ),
    "autobot-backend/services/oauth_bundle_strip.py": ("strip_all",),
    "autobot-slm-backend/api/sso_auth.py": ("oauth_callback",),
    "autobot-slm-backend/services/certificate_deployment.py": ("deploy_certificate",),
    "autobot_shared/npu/integration.py": ("_get_http_client",),
    "autobot_shared/auth/jwt_core.py": (
        "decode_jwt_or_none",
        "verify_password",
    ),
    "autobot_shared/passphrase_encryption.py": (
        "encrypt",
        "decrypt",
    ),
    "autobot_shared/user_management/password_epoch.py": (
        "set_password_epoch",
        "record_password_epoch",
    ),
    "autobot_shared/http_client_manager.py": ("request",),
}
_LOG_METHODS = frozenset({"debug", "info", "warning", "error", "exception", "critical", "log"})
_NAME_HOLDERS = frozenset({"name", "names", "key", "secret_name", "key_name", "key_path", "secret_key_name"})
#: Calls whose result holds their arguments' text, and the receiver's: ``sanitize_log_value`` escapes and shortens,
#: it masks nothing.
_TEXT_CALLS = frozenset({"str", "repr", "join", "format", "list", "sorted", "sanitize_log_value"})
_STRING_METHODS = frozenset(
    "lower upper title casefold strip lstrip rstrip replace split rsplit splitlines encode __str__ "
    "removeprefix removesuffix".split()
)  # the receiver's text is kept
#: String methods with an argument that ends up in the text, and its position; the other arguments only select.
_INSERTED_ARGUMENT = {"replace": 1}
#: An argument is taken for an exception when its annotated class is named like one, or when it is called ``exc``.
_EXCEPTION_NAMES = ("Exception", "Error", "Failed", "Refused")
_TRACEBACK_TEXT = frozenset({"format_exc", "format_exception"})
#: These mask only the shapes they know, so an exception may pass through them only when its class is listed below; one
#: from ``except Exception`` may quote anything. A name is still a name.
_REDACTORS = frozenset({"safe_log_text", "redact_text", "redact_content"})
#: The classes whose text may pass through a redactor, each with the reason it quotes no credential (#23989).
_OWN_TEXTS = {
    "APIKeyPepperNotConfiguredError": "a fixed text with a setting's name",  # pragma: allowlist secret
    "APIKeyServiceError": "a fixed text: no such key, or the above",  # pragma: allowlist secret
    "EpochNotRecordedError": "a fixed text with the user's name",
    "FieldDecryptionError": "the field's name and the class of what failed",
    "JWTDecodeError": "why a token was refused, in our words or the JWT library's, with its id, run or algorithm",
    "JWTExpiredError": "a fixed text",
    "JWTRefreshConflictError": "a fixed text with the token's id",
    "MalformedTokenClaims": "a fixed text",
    "ProviderAuthError": "a provider's name with a field or claim of the token answer, a class name, or why an address "
    "or an ID token was refused; no token",
    "RefreshNotSent": "the provider's name and the class of what failed",
    "RefreshWaitTimeout": "a fixed text with the provider's name",
    "RevocationCheckUnavailable": "a fixed text with the class of what failed",
    "RouteShapeError": "a fixed text about the web framework",
    "SSOAuthenticationError": "refusals written for the person who signs in, with the provider's name",
    "SSOProviderNotFoundError": "the provider's id",
    "VncAuthError": "the step of the handshake and the server's stated reason; the password is never sent as text",
}
#: Classes that are safe in one file only, because of what that file hands to the call that raises.
_SAFE_TEXTS_HERE = {
    (
        "autobot-slm-backend/api/sso_auth.py",
        "SlmVaultError",
    ): "fixed texts; only a rotation's subclasses list entry names",
    ("autobot-slm-backend/api/vnc_proxy.py", "EgressBlockedError"): "the node's address, which holds no credential",
    ("autobot-slm-backend/api/vnc_proxy.py", "WebSocketException"): "the same address, or the server's status",
    ("autobot-slm-backend/api/vnc_proxy.py", "OSError"): "the same address and the system's reason",
    ("autobot-slm-backend/api/vnc_proxy.py", "TimeoutError"): "no text of its own",
    ("autobot-slm-backend/services/ansible_secrets.py", "OSError"): "the path of a playbook file",
    ("autobot-slm-backend/services/ansible_secrets.py", "_Unresolved"): "a file name or role written in a playbook",
    ("autobot-backend/services/credential_reconcile.py", "FileNotFoundError"): "the store's path",
    (
        "autobot-backend/services/credential_reconcile.py",
        "OperationalError",
    ): "a missing table; the query binds nothing",
    ("autobot-backend/services/mcp_bridge_workers/worker_entrypoint.py", "PermissionError"): "why the run token was "
    "refused: our own texts around those of JWTDecodeError",
    ("autobot-backend/initialization/lifespan.py", "_recoverable"): "which store cannot be opened, and its path",
}

_SLM_ROUTES = "autobot-slm-backend/api/secrets.py"
_RENEWAL = "autobot-slm-backend/api/tls.py"
_PROPOSALS = "autobot-backend/api/internal_slm_credential_proposals.py"
_MASKING = "autobot-backend/middleware/builtin/secret_masking.py"
#: ``(file, expression)`` -> ``(sites, why the text is not a stored secret's name or an exception that can carry one)``.
ALLOWED: dict[tuple[str, str], tuple[int, str]] = {
    (_SLM_ROUTES, "name"): (
        1,
        "the one refusal log: the caller gets a fixed text, the operator needs the key (#21734)",
    ),
    (_SLM_ROUTES, "names"): (1, "the same log call: the list its names come from"),
    (_PROPOSALS, "action.name"): (1, "an approval action's name, from the fixed table in slm_credential_actions"),
    (_PROPOSALS, "refusal"): (2, "ClaimRefused and OutcomeRefused carry fixed texts only (slm_credential_claim)"),
    (_MASKING, "name"): (3, "a masking pattern's name, never a stored secret's"),
    ("autobot-backend/services/vault_bound_key.py", "exc"): (1, "a fixed text with an environment variable's name"),
    ("autobot-slm-backend/scripts/encrypt_sso_secrets.py", "exc"): (1, "an ImportError: it names a Python module"),
    ("autobot-slm-backend/services/ansible_secrets.py", "exc"): (
        1,
        "DeploySecretUnavailable: its text names a key of the fixed _SECRET_TO_ANSIBLE_VAR and an exception type",
    ),
    ("autobot-slm-backend/services/tls_credentials.py", "e"): (1, "a certificate parse error; it is public"),
    (_RENEWAL, "error"): (1, "CertificateNotRenewable: our own sentences, for the person who asked (#23965)"),
    ("autobot-backend/services/heartbeat_scheduler.py", "exc"): (1, "a workspace's failure; no credential is read"),
    ("autobot-slm-backend/services/secrets_store_snapshot.py", "safe_log_text(exc)"): (
        2,
        "why a command on the node failed; the commands hold paths, no secret",
    ),
    ("autobot_shared/credential_gated_registry.py", "name"): (1, "a provider's name in the registry"),
    ("autobot_shared/plugin_sdk/credential_binding.py", "name"): (1, "a plugin's name"),
}


def _population(root: Path) -> list[str]:
    try:
        paths = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [
        p
        for p in paths
        if p.endswith(".py")
        and (p in _ALSO_READ or _FILE.search(p.rsplit("/", 1)[-1]))
        and not is_test_filename(p, include_js=False)
        and "/tests/" not in p
        and "/migrations/versions/" not in p
    ]


REACH = declare(
    "secret-names-out-of-logs-scan",
    discover=_population,
    floor=172,  # mid-window: population 192, window (152, 192)
    growth=40,
    what="non-test secrets, credential and vault python files",
    roots=_ROOTS,
)


def _call_name(call: ast.Call) -> str:
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")


def _holds_a_name(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id in _NAME_HOLDERS
    if isinstance(node, ast.Attribute):
        return node.attr in _NAME_HOLDERS
    return isinstance(node, ast.Subscript) and getattr(node.slice, "value", None) in _NAME_HOLDERS


def _leaks(node: ast.AST, caught: Mapping[str, bool], redacted: bool = False) -> Iterator[ast.AST]:
    """The sub-expressions of *node* that put a secret's name or a whole caught exception into its text."""
    if isinstance(getattr(node, "ctx", None), ast.Store):  # a comprehension's target, not a text
        return
    if _holds_a_name(node) or (not redacted and isinstance(node, ast.Name) and node.id in caught):
        yield node
    elif isinstance(node, ast.Call):
        called = _call_name(node)
        handed = [*node.args, *(k.value for k in node.keywords)]
        if called in _REDACTORS and any(caught.get(getattr(n, "id", "")) for arg in handed for n in ast.walk(arg)):
            yield node
        elif called in _TEXT_CALLS | _REDACTORS:
            receiver = [node.func.value] if isinstance(node.func, ast.Attribute) else []
            for arg in [*receiver, *handed]:
                yield from _leaks(arg, caught, redacted or called in _REDACTORS)
        elif called in _STRING_METHODS and isinstance(node.func, ast.Attribute):
            at = _INSERTED_ARGUMENT.get(called)
            inserted = node.args[at : at + 1] if at is not None else []
            for text in [node.func.value, *inserted]:
                yield from _leaks(text, caught, redacted)
        elif called in _TRACEBACK_TEXT and not redacted:
            yield node.func
    elif isinstance(node, ast.Subscript):  # a slice or an item of a text: name[:8], str(exc)[:200]
        yield from _leaks(node.value, caught, redacted)
    elif not isinstance(node, (ast.Attribute, ast.Compare)):
        for child in ast.iter_child_nodes(node):
            yield from _leaks(child, caught, redacted)


def _sink_texts(call: ast.Call) -> list[ast.AST]:
    """What *call* writes to a log, an HTTP detail or an ``errors`` list; empty when it is none of the three."""
    owner = ast.unparse(call.func.value).lower() if isinstance(call.func, ast.Attribute) else ""
    called = _call_name(call)
    if called == "log_once" or (called in _LOG_METHODS and "log" in owner):
        texts = call.args[3:] if called == "log_once" else call.args
        return [*texts, *(k.value for k in call.keywords if k.arg in ("msg", "extra"))]
    if called == "HTTPException":
        return [*call.args[1:2], *(k.value for k in call.keywords if k.arg == "detail")]
    return list(call.args) if called == "append" and "errors" in owner else []


def _prints_the_exception(call: ast.Call) -> bool:
    if _call_name(call) not in _LOG_METHODS | {"log_once"} or not _sink_texts(call):
        return False
    exc_info = [k.value for k in call.keywords if k.arg == "exc_info"]
    return _call_name(call) == "exception" or any(getattr(v, "value", True) for v in exc_info)


def _exceptions_bound_by(node: ast.AST, safe: frozenset[str]) -> dict[str, bool]:
    """The exceptions *node* binds, caught or passed in, each with whether its text may quote anything."""
    if isinstance(node, ast.ExceptHandler) and node.name:
        bound = [(node.name, node.type)]
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        bound = [(arg.arg, arg.annotation) for arg in arguments if arg.annotation]
    else:
        return {}
    named = {name: set(re.findall(r"(\w+)(?![\w.])", ast.unparse(kind))) - {"None"} for name, kind in bound}
    return {
        name: not words <= safe
        for name, words in named.items()
        if isinstance(node, ast.ExceptHandler)
        or name == "exc"
        or any(word.endswith(_EXCEPTION_NAMES) for word in words)
    }


def _texts_kept(handler: ast.ExceptHandler, caught: Mapping[str, bool]) -> dict[str, bool]:
    """The variables that *handler* gives the text of a caught exception, with what holds for that exception."""
    kept: dict[str, bool] = {}
    assigned = list(_assignments(handler))
    for _pass in assigned:  # one text may be made from another
        known = {**caught, **kept}
        for target, value in assigned:
            leaks = [m.id for leak in _leaks(value, known) for m in ast.walk(leak) if isinstance(m, ast.Name)]
            quoted = [known[name] for name in leaks if name in known]
            kept.update({target.id: any(quoted)} if quoted and isinstance(target, ast.Name) else {})
    return kept


def _assignments(handler: ast.ExceptHandler) -> Iterator[tuple[ast.AST, ast.AST]]:
    """Every ``(target, value)`` of *handler*; ``a, b = x, y`` gives two."""
    for node in ast.walk(handler):
        if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) or not node.value:
            continue
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                yield from zip(target.elts, node.value.elts)
            else:
                yield target, node.value


def _calls(
    node: ast.AST, caught: Mapping[str, bool], safe: frozenset[str]
) -> Iterator[tuple[ast.Call, Mapping[str, bool]]]:
    """Every call under *node* with the exceptions bound where it stands."""
    caught = {**caught, **_exceptions_bound_by(node, safe)}
    if isinstance(node, ast.ExceptHandler):
        caught = {**caught, **_texts_kept(node, caught)}
    if isinstance(node, ast.Call):
        yield node, caught
    for child in ast.iter_child_nodes(node):
        yield from _calls(child, caught, safe)


def _parts(source: str, only: tuple[str, ...]) -> list[ast.AST]:
    """The whole tree of *source*, or the functions and classes named in *only*."""
    tree = parse(source)
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    return [n for n in ast.walk(tree) if isinstance(n, kinds) and n.name in only] if only else [tree]


def find(source: str, only: tuple[str, ...] = (), rel: str = "") -> list[tuple[int, str]]:
    """``(line, expression)`` of each leak in *source*, the file *rel*, or in the parts of it named in *only*."""
    found, safe = [], frozenset({*_OWN_TEXTS, *(kind for path, kind in _SAFE_TEXTS_HERE if path == rel)})
    for call, caught in (pair for part in _parts(source, only) for pair in _calls(part, {}, safe)):
        found += [(call.lineno, ast.unparse(leak)) for text in _sink_texts(call) for leak in _leaks(text, caught)]
        if _prints_the_exception(call):
            found.append((call.lineno, "exc_info"))
    return found


def _measure(root: Path) -> list[tuple[str, int, str]]:
    return [
        (rel, line, leak)
        for rel in _population(root)
        for line, leak in find((root / rel).read_text(encoding="utf-8", errors="replace"), _ALSO_READ.get(rel, ()), rel)
    ]


def test_no_secret_name_or_raw_exception_reaches_a_log_a_detail_or_an_error_list() -> None:
    REACH.examined(repo_root())
    measured = _measure(repo_root())
    counts = Counter((rel, leak) for rel, _line, leak in measured)
    bad = [
        f"{rel}:{line}: {leak}"
        for rel, line, leak in measured
        if counts[(rel, leak)] > ALLOWED.get((rel, leak), (0, ""))[0]
    ]
    assert not bad, (
        "a secret's name or a raw exception reaches a log, an HTTP detail or an error list (#21900). Leave the name "
        "out, log type(exc).__name__, and answer with autobot_shared.http_refusal.fixed_refusal:\n" + "\n".join(bad)
    )


def test_every_allowed_site_still_exists() -> None:
    live = Counter((rel, leak) for rel, _line, leak in _measure(repo_root()))
    gone = {site: (count, live[site]) for site, (count, _why) in ALLOWED.items() if live[site] < count}
    assert not gone, f"lower or delete these entries, (allowed, found): {gone}"


def test_every_part_read_by_name_still_exists() -> None:
    for rel, only in _ALSO_READ.items():
        parts = _parts((repo_root() / rel).read_text(encoding="utf-8"), only)
        assert not only or {part.name for part in parts} == set(only), f"{rel}: a part was renamed: {only}"


def test_the_detector_reads_only_the_parts_it_is_given() -> None:
    source = "def a(name):\n    logger.info(name)\ndef b(name):\n    logger.info(name)\n"
    assert find(source, ("b",)) == [(4, "name")]


def test_the_detector_sees_each_shape_it_refuses() -> None:
    raised = "def h(name, data, row):\n    try:\n        run()\n    except ValueError as exc:\n        {}\n"
    for line, leak in (
        ('logger.error("failed %s", name)', "name"),
        ('logger.info(f"stored {data.key}")', "data.key"),
        ('logger.info("prepared \'%s\'", row["name"])', "row['name']"),
        ('logger.info("stored %s", safe_log_text(", ".join(names)))', "names"),
        ('logger.error("failed: %s", exc)', "exc"),
        ('logger.error("failed: %s", str(exc))', "exc"),
        ('logger.exception("failed")', "exc_info"),
        ('logger.error("failed", exc_info=True)', "exc_info"),
        ("raise HTTPException(status_code=404, detail=f\"Secret '{name}' not found\")", "name"),
        ("raise HTTPException(409, str(exc))", "exc"),
        ('logger.info("stored %s", name[:8])', "name"),
        ('logger.error("failed: %s", str(exc)[:200])', "exc"),
        ('logger.error("failed: %s", str(exc).strip())', "exc"),
        ('logger.info("stored %s", data.key.lower())', "data.key"),
        ('logger.error("failed: %s", exc.__str__())', "exc"),
        ('logger.error("failed: %s", traceback.format_exc())', "traceback.format_exc"),
        ('logger.log(logging.ERROR, "failed: %s", exc)', "exc"),
        ('log_once(logger, logging.ERROR, "one", "failed: %s", exc)', "exc"),
        ('logger.info("stored", extra={"secret": name})', "name"),
        ("logger.info(msg=name)", "name"),
        ('log_once(logger, logging.ERROR, "one", msg=name)', "name"),
        ('logger.error("failed: %s", sanitize_log_value(exc))', "exc"),
        ('logger.info("stored x".replace("x", name))', "name"),
        ('logger.info(name.join(["a", "b"]))', "name"),
        ('result["errors"].append(f"no key {row[\'name\']}")', "row['name']"),
    ):
        assert [found for _line, found in find(raised.format(line))] == [leak], line


def test_an_unlisted_exception_may_not_pass_through_a_redactor() -> None:
    raised = "def h():\n    try:\n        run()\n    except {} as exc:\n        logger.error(safe_log_text(exc))\n"
    for kind in ("Exception", "(JWTDecodeError, Exception)", "BaseException", "ValueError", "aiohttp.ClientError"):
        assert find(raised.format(kind)) == [(5, "safe_log_text(exc)")], kind
    for kind in ("JWTDecodeError", "(JWTDecodeError, errors.JWTExpiredError)"):
        assert find(raised.format(kind)) == [], kind


def test_a_class_listed_for_one_file_is_refused_in_another() -> None:
    raised = "def h():\n    try:\n        run()\n    except {} as exc:\n        logger.error(safe_log_text(exc))\n"
    for rel, kind in _SAFE_TEXTS_HERE:
        assert find(raised.format(kind), rel=rel) == [], (rel, kind)
        assert find(raised.format(kind), rel="autobot-backend/other.py") == [(5, "safe_log_text(exc)")], kind


def test_every_class_with_a_reason_is_still_caught_where_it_was_read() -> None:
    texts = {rel: (repo_root() / rel).read_text(encoding="utf-8") for rel in _population(repo_root())}
    caught = {rel: set(re.findall(r"\w+", " ".join(re.findall(r"except ([^:]+):", t)))) for rel, t in texts.items()}
    gone = [kind for kind in _OWN_TEXTS if not any(kind in kinds for kinds in caught.values())]
    gone += [entry for entry in _SAFE_TEXTS_HERE if entry[1] not in caught[entry[0]]]
    assert not gone, f"no handler catches these any more; delete the entries: {gone}"


def test_an_exception_passed_in_counts_as_caught() -> None:
    passed = "def h({}):\n    logger.error('failed: %s', {})\n"
    for argument, logged, leaks in (
        ("error: Exception", "error", ["error"]),
        ("*, error: 'OSError | None' = None", "error", ["error"]),
        ("error: Exception", "safe_log_text(error)", ["safe_log_text(error)"]),
        ("error: Exception", "safe_log_text(value=error)", ["safe_log_text(value=error)"]),
        ("error: Exception", "describe_failure(error)", []),
        ("why: TelegramRequestFailed", "why", ["why"]),
        ("why: ClaimRefused", "why", ["why"]),
        ("exc: NotInTheList", "exc", ["exc"]),
        ("text: str", "text", []),
    ):
        assert [leak for _line, leak in find(passed.format(argument, logged))] == leaks, argument


def test_a_variable_that_holds_the_text_of_an_exception_counts_as_it() -> None:
    raised = "def h():\n    try:\n        run()\n    except {} as exc:\n        {}\n"
    for lines, leaks in (
        ("text = str(exc); logger.error('failed: %s', text)", ["text"]),
        ("text: str = f'why: {exc}'; logger.error(text)", ["text"]),
        ("first = str(exc); text = first[:80]; logger.error(text)", ["text"]),
        ("logger.error(text) if (text := repr(exc)) else None", ["text"]),
        ("text = str(exc); logger.error(safe_log_text(text))", ["safe_log_text(text)"]),
        ("text = 'failed: '; text += str(exc); logger.error(text)", ["text"]),
        ("text, code = str(exc), 5; logger.error('%s %s', text, code)", ["text"]),
        ("text = describe_failure(exc); logger.error(text)", []),
        ("kind = type(exc).__name__; logger.error(kind)", []),
        ("code = exc.status; logger.error('failed: %s', code)", []),
    ):
        assert [leak for _line, leak in find(raised.format("ValueError", lines))] == leaks, lines
    known = "text = str(exc); logger.error(safe_log_text(text))"
    assert find(raised.format("JWTDecodeError", known)) == []


def test_the_detector_passes_the_accepted_forms() -> None:
    raised = "def h(name):\n    try:\n        run()\n    except JWTDecodeError as exc:\n        {}\n"
    for line in (
        'logger.error("failed: %s", type(exc).__name__)',
        'logger.error("failed: %s", describe_failure(exc))',
        'logger.error("failed: %s", safe_log_text(exc))',
        'logger.info("deleted (ref: %s)", secret_log_ref(name))',
        'logger.error("failed", exc_info=False)',
        'logger.info("stored x".replace("x", "y"))',
        'logger.info("stored x".replace(name, "a secret"))',
        'logger.info("stored x".removeprefix(name))',
        'log_once(logger, logging.ERROR, name, msg="failed")',
        'log_once(logger, logging.ERROR, name, "failed: %s", type(exc).__name__)',
        'logger.info("%s stored", count[:2])',
        "raise fixed_refusal(404)",
        "raise KeyError(name)",
        "names.append(name)",
    ):
        assert find(raised.format(line)) == [], line
