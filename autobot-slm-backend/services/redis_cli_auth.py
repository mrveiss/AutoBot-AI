# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Authenticated ``redis-cli`` for the SLM: over SSH (#16627) and on its own host (#23851).

The credential comes from its canonical source -- the SLM-generated secret, surfaced
through ``autobot_shared.ssot_config`` -- not from grepping a node's config file,
which ``roles/redis`` never renders (#16625). It is sent as ``--user <name>`` with the
secret on the SSH session's stdin: the remote shell reads it into ``REDISCLI_AUTH``,
so it never appears in the argv of ``ssh`` on this host or of ``redis-cli`` on the
node, where any local user could read it from the process list.

Every command names the configured port: without ``-p``, ``redis-cli`` asks 6379 (#23851).
"""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass

from autobot_shared.secret_redaction import LOG_MASK
from autobot_shared.ssot_config import config as ssot_config

#: Remote shell prefix: read one stdin line into the env var redis-cli authenticates with.
_STDIN_TO_REDISCLI_ENV = "IFS= read -r REDISCLI_AUTH && export REDISCLI_AUTH && "
#: How the formatted output of ``redis-cli`` writes these bytes; any other byte outside printable ASCII is ``\xNN``.
_ESCAPES = {34: '\\"', 92: "\\\\", 10: "\\n", 13: "\\r", 9: "\\t", 7: "\\a", 8: "\\b"}


@dataclass(frozen=True)
class RedisCliAuth:
    """How one SSH session runs authenticated ``redis-cli`` commands."""

    user_flag: str
    stdin: bytes | None

    def remote(self, *redis_args: str) -> str:
        """The remote shell command running ``redis-cli <args>`` for each of *redis_args*."""
        prefix = _STDIN_TO_REDISCLI_ENV if self.stdin else ""
        client = f"redis-cli -p {ssot_config.port.redis} {self.user_flag}"
        return prefix + " && ".join(f"{client}{args}" for args in redis_args)

    def local(self, *args: str) -> tuple[list[str], dict[str, str]]:
        """Argv and environment for one command on this host.

        No shell: a timeout then stops ``redis-cli`` itself. The path is absolute because the service's
        ``PATH`` may hold only its venv. The credential goes in the environment, never in the argv.
        """
        argv = ["/usr/bin/redis-cli", "-p", str(ssot_config.port.redis), *shlex.split(self.user_flag), *args]
        env = dict(os.environ)
        if self.stdin:
            env["REDISCLI_AUTH"] = self.stdin.decode().removesuffix("\n")
        return argv, env


def redis_cli_auth(secret: str | None = None) -> RedisCliAuth:
    """Auth for *secret*, or for the canonical one when omitted; none when there is none.

    The username is the canonical ACL user, ``default`` when unset: ``AUTH default``
    with the secret succeeds while the server is nopass and still once it enforces
    that same secret, whereas the one-argument form is refused by a nopass server.
    """
    secret = ssot_config.redis.password if secret is None else secret
    if not secret:
        return RedisCliAuth(user_flag="", stdin=None)
    username = ssot_config.redis.username or "default"
    return RedisCliAuth(user_flag=f"--user {shlex.quote(username)} ", stdin=f"{secret}\n".encode())


def config_get_values(output: str, *names: str) -> dict[str, str]:
    """The values of *names* in the output of ``CONFIG GET <name>`` commands; one Redis did not answer is missing.

    Each name is looked up rather than every second line taken: a message of ``ssh`` may come before the replies.
    """
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return {name: lines[lines.index(name) + 1] for name in names if name in lines[:-1]}


def mask_redis_password(text: str) -> str:
    """*text* from ``redis-cli`` with the configured password masked, as it is and as formatted output escapes it."""
    secret = ssot_config.redis.password
    if not secret:
        return text
    escaped = "".join(_ESCAPES.get(b) or (chr(b) if 32 <= b < 127 else f"\\x{b:02x}") for b in secret.encode())
    return text.replace(escaped, LOG_MASK).replace(secret, LOG_MASK)
