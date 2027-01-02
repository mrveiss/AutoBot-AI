# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Print the Ollama URL a backend configured by one env file dials (#18357).

``python -m autobot_shared.ssot_ollama_env_file < backend.env``, for deployment tasks: they ask this instead of
reading the address variables themselves. With ``--embedding`` it is the server the knowledge base embeds on.
With ``--service-env`` the file is one a service manager loads, which ignores an ``export`` line, so an
address on such a line has no answer.
The file on stdin is the only source (neither the caller's environment nor the project ``.env`` counts), and
the answer is ``ssot_ollama_host``'s, so it follows that precedence and carries no credentials.
Only the URL goes to stdout; an empty or unreadable input exits non-zero.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, TypeVar, cast

from dotenv import dotenv_values
from dotenv.parser import parse_stream

if TYPE_CHECKING:
    from autobot_shared.ssot_config import AutoBotConfig, PortConfig

_Settings = TypeVar("_Settings")

# The settings an address is read from.
_ADDRESS_NAME = r"(?:\w*OLLAMA\w*|\w*LLAMAINDEX\w*ENDPOINT)"
# systemd keeps " # note" as part of an unquoted value and dotenv drops it: the two would name different servers.
_COMMENTED_ADDRESS = re.compile(r"^\s*(?:export\s+)?" + _ADDRESS_NAME + r"""\s*=\s*[^'"\s][^\n]*\s#""", re.IGNORECASE)
_EXPORTED_ADDRESS = re.compile(r"^\s*export\s+" + _ADDRESS_NAME + r"\s*=", re.IGNORECASE)


def _without_env_file(settings: Callable[..., _Settings]) -> _Settings:
    """*settings* read from the process environment only, not the project ``.env``."""
    return settings(_env_file=None)


def _refuse_an_unusable_port(settings: type[PortConfig], used: int) -> None:
    """Raise ``ValueError`` when the environment names a port other than *used*.

    The settings replace an unusable port by the default (#15576), so that a service starts. Here the default would
    be the address of a server that nobody named.
    """
    name = settings.model_fields["ollama"].alias
    for given in (value for key, value in os.environ.items() if key.upper() == name):
        if int(given) != used:
            raise ValueError(f"{name} is not a port")


def url_from_environment(embedding: bool = False) -> str:
    """The URL to dial for the process environment alone; the knowledge base's when *embedding*.

    ``ValueError`` when the environment holds a port or an address that cannot be used.
    """
    from autobot_shared.ssot_config import LLMConfig, PortConfig, VMConfig
    from autobot_shared.ssot_ollama_host import OllamaAddressSettings, apply_ollama_address, configured_ollama_url

    # The four parts an address comes from; the whole configuration would read the project file for each.
    parts = SimpleNamespace(
        vm=_without_env_file(VMConfig),
        port=_without_env_file(PortConfig),
        llm=_without_env_file(LLMConfig),
        ollama_inputs=_without_env_file(OllamaAddressSettings),
    )
    _refuse_an_unusable_port(PortConfig, parts.port.ollama)
    config = cast("AutoBotConfig", parts)
    apply_ollama_address(config)
    if embedding:  # a chosen endpoint without its credentials; an unchosen one already is the address below
        value, name = config.llm.llamaindex_embedding_endpoint, "AUTOBOT_LLAMAINDEX_EMBEDDING_ENDPOINT"
        if "://" not in value:
            return ""  # kept as written, and the client picks the port for a bare host: no answer here
        return configured_ollama_url(config, value, name) or config.llm.ollama_endpoint
    return config.llm.ollama_endpoint


def values_of(text: str, service_env: bool = False) -> dict[str, str]:
    """The settings in *text*; empty when a line cannot be read, or an address on it is read two ways.

    *service_env*: a service manager loads the file, so an ``export`` line naming an address is read two ways too.
    """
    for binding in parse_stream(io.StringIO(text)):
        line = binding.original.string
        if binding.error or _COMMENTED_ADDRESS.match(line) or (service_env and _EXPORTED_ADDRESS.match(line)):
            return {}
    # systemd expands no reference, and expanding one here would read the caller's environment.
    settings = dotenv_values(stream=io.StringIO(text), interpolate=False)
    values = {name: value for name, value in settings.items() if value is not None}
    # A reference left in an address: the service manager keeps it as text, other readers fill it in.
    if any(re.fullmatch(_ADDRESS_NAME, name, re.IGNORECASE) and "$" in value for name, value in values.items()):
        return {}
    return values


def main() -> int:
    values = values_of(sys.stdin.read(), service_env="--service-env" in sys.argv[1:])
    if not values:
        return 1
    os.environ.clear()  # this process exists for this one question
    os.environ.update(values)
    with contextlib.redirect_stdout(sys.stderr):  # nothing but the answer on stdout
        try:
            url = url_from_environment("--embedding" in sys.argv[1:])
        except ValueError as error:  # its text can quote the file's values
            sys.stderr.write(f"{type(error).__name__}\n")
            return 1
    if not url:
        return 1
    sys.stdout.write(f"{url}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
