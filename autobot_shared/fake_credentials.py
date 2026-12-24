# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Key-shaped fake values, built at run time (#23632).

Credentials live in the secrets manager, so no tracked file may hold a key-shaped literal, example and
test keys included. Code that needs such a value (a redaction test, a detector test, demo input for an
analyzer) builds it here from parts. ``repo_tests/no_keyshaped_literals_23632_test.py`` enforces it.

None of these values was ever issued by a provider.
"""

_ALNUM = "a1B2c3D4e5F6g7H8i9J0"


def _filler(length: int) -> str:
    return (_ALNUM * (length // len(_ALNUM) + 1))[:length]


def aws_access_key_id(prefix: str = "AKIA", body: str | None = None) -> str:
    """AWS access key id shape: a 4-letter prefix and 16 uppercase characters. *body* replaces the 16."""
    return prefix + ("IOSFODNN7" + "EXAMPLE" if body is None else body)


def aws_secret_access_key() -> str:
    """AWS secret access key shape: 40 base64 characters."""
    return "/".join(("wJalr" + "XUtnFEMI", "K7MDENG", "bPxRfiCY" + "EXAMPLE" + "KEY"))


def openai_api_key(length: int = 32, body: str | None = None) -> str:
    """``sk-`` provider key shape. *body* sets what follows the prefix."""
    return "sk-" + (_filler(length) if body is None else body)


def github_token(length: int = 36, body: str | None = None) -> str:
    """GitHub personal access token shape."""
    return "ghp_" + (_filler(length) if body is None else body)


def slack_bot_token(body: str = "test-token") -> str:
    """Slack bot token shape."""
    return "xoxb-" + body


def gitlab_token(length: int = 20) -> str:
    """GitLab personal access token shape."""
    return "glpat-" + _filler(length)


def jwt_token() -> str:
    """Three-segment JWT shape with a signature that verifies against nothing."""
    return ".".join(("eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NTY3ODkwIn0", "abcdefghijklmnop"))


def pem_marker(edge: str = "BEGIN", kind: str = "") -> str:
    """One PEM private-key delimiter line; *kind* is ``""``, ``"RSA"``, ``"OPENSSH"`` and so on."""
    label = f"{kind} PRIVATE" if kind else "PRIVATE"
    return f"-----{edge} {label} KEY-----"


def pem_private_key(body: str, kind: str = "") -> str:
    """A PEM private-key block around *body*."""
    return "\n".join((pem_marker("BEGIN", kind), body, pem_marker("END", kind)))
