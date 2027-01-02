# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat's ``/secrets`` commands, on the Secrets routes' own functions (#24470, #211).

The commands hold no rule of their own. The caller is the chat request's signed-in person, admitted by the routes'
``check_admin_permission``; each action is then the route function of ``api.secrets`` called with that request, so the
rate limit, ownership stamp, name rules, audit records and delete rule are the page's. A turn with no request has no
caller and is refused. No reply carries a secret value, and :func:`masked_chat_text` is the form in which the typed
command may be stored or logged: a word typed where a name goes is kept only when it is a secret's name.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

from fastapi import HTTPException, Request

from auth_middleware import check_admin_permission
from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER
from autobot_shared.security.failure_description import describe_failure
from slash_command_handler import Command, CommandType, SlashCommandResult
from slash_command_text import command_text

logger = get_logger(__name__)

_SECRETS_COMMAND = re.compile(r"^/secrets?(?:@\w+)?(?!\S)(?P<args>.*)$", re.IGNORECASE | re.DOTALL)
_SECRET_TYPES = ("ssh_key", "password", "api_key", "token", "certificate", "database_url", "other")
_SUBCOMMANDS = ("list", "types", "add", "show", "delete", "transfer")
_TARGETS = ("to-general", "to-chat")

NO_CALLER = "❌ I do not know who is asking, so nothing was read or changed."
NOT_ADMIN = "❌ Only an administrator can use secrets, as on the Secrets page; nothing was read or changed."
_IN_LOG = "The reason is in the server log."
_INVALID = "Check its name (letters, digits, `_`, `-` and `.` only) and the length of its value."
_BY_STATUS = {
    400: _INVALID,
    403: "Access is denied.",
    404: "It was not found.",
    429: "Too many secrets requests; try again in a minute.",
}
_FAILED = {
    "add": "The secret could not be created.",
    "delete": "The secret could not be deleted.",
    "transfer": "The secret could not be transferred.",
}


def secrets_command_args(message: str) -> str | None:
    """What follows ``/secrets`` (or ``/secret``), "" when nothing does; None when *message* is another one."""
    match = _SECRETS_COMMAND.match(command_text(message)) if isinstance(message, str) else None
    return None if match is None else match.group("args").strip()


def scanned_chat_message(message: str, chat_id: str, scan: Callable[[str, str], str]) -> str:
    """*message* as a chat route passes it on: a ``/secrets`` command as typed, anything else through *scan*.

    The command's turn goes to no model and stores only :func:`masked_chat_text`, while the scan would alter or refuse
    the value being saved.
    """
    return message if secrets_command_args(message) is not None else scan(message, chat_id)


def _plain_words(words: list[str], named: bool) -> int:
    """How many leading words of a command are not a value; *named* says its name word is a secret's name."""
    subcommand = words[0].lower()
    if subcommand not in _SUBCOMMANDS:
        return 0
    if not named:
        return 1
    if subcommand == "add":
        return 3 if len(words) > 3 and words[2] in _SECRET_TYPES else 1
    if subcommand == "transfer":
        return 3 if len(words) > 2 and words[2] in _TARGETS else 2
    return 2


def masked_chat_text(message: str, named: bool = False) -> str:
    """*message* with whatever a ``/secrets`` command may carry as a value replaced; any other text unchanged."""
    words = (secrets_command_args(message) or "").split()
    if not words:
        return message
    kept = _plain_words(words, named)
    if len(words) <= kept:
        return message
    return " ".join(["/secrets", *words[:kept], REDACTED_PLACEHOLDER])


def _reply(content: str, success: bool = False) -> SlashCommandResult:
    return SlashCommandResult(success=success, command_type=CommandType.SECRETS, content=content)


def _body(response: Any) -> dict:
    """The data a route answered with."""
    return json.loads(response.body)


async def _caller_refusal(request: Request | None) -> str | None:
    """None when the Secrets routes would admit the chat request's person, else the sentence that refuses."""
    if request is None:
        return NO_CALLER
    try:
        await check_admin_permission(request)
    except Exception as exc:  # noqa: BLE001 -- a caller that cannot be established is not admitted
        logger.warning("Secrets command refused: %s", describe_failure(exc))
        return NOT_ADMIN if getattr(exc, "status_code", None) == 403 else NO_CALLER
    return None


def _why(exc: Exception) -> str:
    """A fixed sentence for a failed route call; never the exception's own text (#21900)."""
    from api.secrets_delete_outcome import public_reason

    if reason := public_reason(exc):
        return reason
    if isinstance(exc, HTTPException):
        return _BY_STATUS.get(exc.status_code, _IN_LOG)
    return _INVALID if isinstance(exc, ValueError) else _IN_LOG


class _SecretsAction(Command):
    """One admitted subcommand: ``run`` calls the route functions, ``execute`` words a failure."""

    verb = ""
    #: True once the typed name turned out to be a secret's.
    named_secret = False

    def __init__(self, args: str | None, chat_id: str | None, request: Request):
        self.args = args
        self.chat_id = chat_id
        self.request = request

    async def execute(self) -> SlashCommandResult:
        try:
            return await self.run()
        except Exception as exc:  # noqa: BLE001 -- its text can carry the value (#21900)
            logger.error("Secrets command failed: %s", describe_failure(exc))
            failed = _FAILED.get(self.verb, "The secrets command failed.")
            return _reply(f"❌ {failed} {_why(exc)}")

    async def run(self) -> SlashCommandResult:
        raise NotImplementedError

    async def listed(self) -> list[dict]:
        """The list route's entries that this chat can name."""
        from api import secrets as routes

        response = await routes.list_secrets(
            http_request=self.request, chat_id=self.chat_id, scope=None, admin_check=True
        )
        return _body(response)["secrets"]

    async def named(self, name: str) -> tuple[dict | None, SlashCommandResult | None]:
        """The one entry called *name*, else the reply that says why there is none to act on."""
        matches = [entry for entry in await self.listed() if entry.get("name") == name]
        self.named_secret = bool(matches)
        if len(matches) == 1:
            return matches[0], None
        if matches:
            return None, _reply("❌ Several secrets share this name; use the Secrets page to pick one.")
        return None, _reply("❌ No secret has that name.")


class _ListSecrets(_SecretsAction):
    async def run(self) -> SlashCommandResult:
        entries = await self.listed()
        if not entries:
            return _reply(
                "## 🔐 Your Secrets\n\nNo secrets found.\n\n**Add a secret:**\n  • `/secrets add <name> <type> <value>`",
                success=True,
            )
        lines = ["## 🔐 Your Secrets", "", f"Found {len(entries)} secret(s):", ""]
        for entry in entries[:15]:
            scope = "💬" if entry.get("scope") == "chat" else "🌐"
            lines.append(f"  • `{entry.get('name', 'unknown')}` ({entry.get('type', 'unknown')}) {scope}")
        if len(entries) > 15:
            lines.append(f"  ... and {len(entries) - 15} more")
        lines += ["", "**Scope:** 💬 = Chat-scoped, 🌐 = General", "", "**Commands:**"]
        lines += ["  • `/secrets show <name>` - View details", "  • `/secrets delete <name>` - Remove secret"]
        return _reply("\n".join(lines), success=True)


class _AddSecret(_SecretsAction):
    verb = "add"

    async def run(self) -> SlashCommandResult:
        parts = (self.args or "").split(maxsplit=2)
        if len(parts) < 3:
            return _reply("❌ Missing arguments. Usage: `/secrets add <name> <type> <value>`")
        name, secret_type, value = parts
        if secret_type not in _SECRET_TYPES:
            return _reply(f"❌ Invalid type.\n\nValid types: {', '.join(_SECRET_TYPES)}")
        if value == REDACTED_PLACEHOLDER:  # a stored or shown line sent again carries no value (#24482)
            return _reply("❌ That is the hidden form of a value, not the value. Type the command again.")
        from api import secrets as routes

        request = routes.SecretCreateRequest(
            name=name,
            type=secret_type,
            scope=routes.ChatSecretScope.CHAT if self.chat_id else routes.ChatSecretScope.GENERAL,
            value=value,
            chat_id=self.chat_id,
            description="Created via /secrets add command",
        )
        await routes.create_secret(request, self.request, admin_check=True)
        self.named_secret = True
        scope_text = "chat-scoped 💬" if self.chat_id else "general 🌐"
        return _reply(
            f"## ✅ Secret Created\n\n**Name:** `{name}`\n**Type:** {secret_type}\n**Scope:** {scope_text}\n\n"
            "Your secret has been encrypted and stored.",
            success=True,
        )


class _ShowSecret(_SecretsAction):
    async def run(self) -> SlashCommandResult:
        if not self.args:
            return _reply("❌ Please provide a secret name: `/secrets show <name>`")
        target, refused = await self.named(self.args)
        if refused:
            return refused
        from api import secrets as routes

        response = await routes.get_secret(target["id"], self.request, chat_id=self.chat_id, admin_check=True)
        secret = _body(response)
        masked = REDACTED_PLACEHOLDER if secret.get("value") else "(empty)"
        description = secret.get("description", "")
        desc_line = f"\n**Description:** {description}" if description else ""
        scope_text = "Chat" if secret.get("scope") == "chat" else "General"
        return _reply(
            f"## 🔐 Secret: {self.args}\n\n**Type:** {secret.get('type', 'unknown')}\n**Scope:** {scope_text}\n"
            f"**Value (masked):** `{masked}`{desc_line}\n\n"
            "📋 The value is not shown in chat. Use the Secrets page to read it.",
            success=True,
        )


class _DeleteSecret(_SecretsAction):
    verb = "delete"

    async def run(self) -> SlashCommandResult:
        if not self.args:
            return _reply("❌ Please provide a secret name: `/secrets delete <name>`")
        target, refused = await self.named(self.args)
        if refused:
            return refused
        from api import secrets as routes

        await routes.delete_secret(
            target["id"], self.request, chat_id=self.chat_id, dependents_digest=None, admin_check=True
        )
        return _reply(f"## ✅ Secret Deleted\n\n`{self.args}` has been permanently removed.", success=True)


class _TransferSecret(_SecretsAction):
    verb = "transfer"

    async def run(self) -> SlashCommandResult:
        if not self.args:
            return _reply("❌ Usage: `/secrets transfer <name> [to-general|to-chat]`")
        name, *rest = self.args.split()
        target, refused = await self.named(name)
        if refused:
            return refused
        from api import secrets as routes

        general = (rest[0] if rest else "to-general") == "to-general"
        request = routes.SecretTransferRequest(
            secret_ids=[target["id"]],
            target_scope=routes.ChatSecretScope.GENERAL if general else routes.ChatSecretScope.CHAT,
            target_chat_id=None if general else self.chat_id,
        )
        response = await routes.transfer_secrets(request, self.request, chat_id=self.chat_id, admin_check=True)
        result = _body(response)["result"]
        if result.get("transferred"):
            return _reply(
                f"## ✅ Secret Transferred\n\n`{name}` is now {'General 🌐' if general else 'Chat 💬'}.", True
            )
        reasons = ", ".join(str(item.get("reason", "")) for item in result.get("failed", []))
        return _reply(f"❌ Failed to transfer secret: {reasons}")


_USAGE = """## 🔐 Secrets Management Commands

**Usage:** `/secrets <subcommand> [options]`

**Subcommands:**

| Command | Description |
|---------|-------------|
| `/secrets list` | List all accessible secrets |
| `/secrets add <name> <type> <value>` | Add a new secret |
| `/secrets show <name>` | Show a secret's details (never its value) |
| `/secrets delete <name>` | Delete a secret |
| `/secrets transfer <name> [to-general]` | Transfer secret scope |
| `/secrets types` | Show available secret types |

These commands need an administrator, as the Secrets page does.

**Examples:**
  • `/secrets add my-api-key api_key sk-xxx...` - Add an API key
  • `/secrets list` - List all secrets
  • `/secrets show my-api-key` - View details
  • `/secrets transfer my-api-key to-general` - Move to general scope

**Scopes:**
  • **Chat-scoped**: Only accessible in current conversation (default)
  • **General**: Accessible across all conversations"""

_TYPES = """## 🔐 Secret Types

| Type | Description | Use Case |
|------|-------------|----------|
| `ssh_key` | SSH private/public keys | Remote server access |
| `password` | Passwords & passphrases | Authentication |
| `api_key` | API keys for services | External API access |
| `token` | Authentication tokens | OAuth, JWT tokens |
| `certificate` | X.509 certificates | TLS/SSL, signing |
| `database_url` | Database connection strings | Database access |
| `other` | Other sensitive data | Custom use |

**Usage:**
```
/secrets add <name> <type> <value>
```"""

_ACTIONS = {
    "list": _ListSecrets,
    "add": _AddSecret,
    "show": _ShowSecret,
    "delete": _DeleteSecret,
    "transfer": _TransferSecret,
}


class SecretsCommand(Command):
    """``/secrets``: admits the caller once, then runs the subcommand as that request."""

    #: True once the command's name word turned out to be a secret's, for :func:`masked_chat_text`.
    named_secret = False

    def __init__(self, args: str | None, chat_id: str | None = None, request: Request | None = None):
        self.args = args
        self.chat_id = chat_id
        self.request = request

    async def execute(self) -> SlashCommandResult:
        if refusal := await _caller_refusal(self.request):
            return _reply(refusal)
        parts = (self.args or "").strip().split(maxsplit=1)
        if not parts:
            return _reply(_USAGE, success=True)
        subcommand = parts[0].lower()
        if subcommand == "types":
            return _reply(_TYPES, success=True)
        action = _ACTIONS.get(subcommand)
        if action is None:
            return _reply("❓ Unknown subcommand. Use `/secrets` for available commands.")
        running = action(parts[1] if len(parts) > 1 else None, self.chat_id, self.request)
        result = await running.execute()
        self.named_secret = running.named_secret
        return result
