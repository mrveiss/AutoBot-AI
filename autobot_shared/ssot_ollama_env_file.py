# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Print the Ollama URL a backend configured by one env file dials (#18357).

``python -m autobot_shared.ssot_ollama_env_file < backend.env``, for deployment tasks: they ask this instead of
reading the address variables themselves. The file on stdin is the only source (neither the caller's environment
nor the project ``.env`` counts), and the answer is ``ssot_ollama_host``'s, so it follows that precedence and
carries no credentials. Only the URL goes to stdout; an empty or unreadable input exits non-zero.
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
    from autobot_shared.ssot_config import AutoBotConfig

_Settings = TypeVar("_Settings")

# systemd keeps " # note" as part of an unquoted value and dotenv drops it: the two would name different servers.
_COMMENTED_ADDRESS = re.compile(r"""^\s*(?:export\s+)?\w*OLLAMA\w*\s*=\s*[^'"\s][^\n]*\s#""", re.IGNORECASE)


def _without_env_file(settings: Callable[..., _Settings]) -> _Settings:
    """*settings* read from the process environment only, not the project ``.env``."""
    return settings(_env_file=None)


def url_from_environment() -> str:
    """The URL to dial for the process environment alone."""
    from autobot_shared.ssot_config import LLMConfig, PortConfig, VMConfig
    from autobot_shared.ssot_ollama_host import OllamaAddressSettings, apply_ollama_address

    # The four parts an address comes from; the whole configuration would read the project file for each.
    parts = SimpleNamespace(
        vm=_without_env_file(VMConfig),
        port=_without_env_file(PortConfig),
        llm=_without_env_file(LLMConfig),
        ollama_inputs=_without_env_file(OllamaAddressSettings),
    )
    config = cast("AutoBotConfig", parts)
    apply_ollama_address(config)
    return config.llm.ollama_endpoint


def values_of(text: str) -> dict[str, str]:
    """The settings in *text*; empty when a line cannot be read, or an address on it is read two ways."""
    for binding in parse_stream(io.StringIO(text)):
        if binding.error or _COMMENTED_ADDRESS.match(binding.original.string):
            return {}
    # systemd expands no reference, and expanding one here would read the caller's environment.
    settings = dotenv_values(stream=io.StringIO(text), interpolate=False)
    return {name: value for name, value in settings.items() if value is not None}


def main() -> int:
    values = values_of(sys.stdin.read())
    if not values:
        return 1
    os.environ.clear()  # this process exists for this one question
    os.environ.update(values)
    with contextlib.redirect_stdout(sys.stderr):  # nothing but the answer on stdout
        try:
            url = url_from_environment()
        except ValueError as error:  # its text can quote the file's values
            sys.stderr.write(f"{type(error).__name__}\n")
            return 1
    sys.stdout.write(f"{url}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
