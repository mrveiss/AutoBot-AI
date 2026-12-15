# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LlamaIndex models that read their provider key from the vault on every call (#23131, #22628).

``Settings.llm`` and ``Settings.embed_model`` are built once, at configure time, and the SDK
client inside them keeps the key it was built with. A rotation in ``/secrets`` would not reach
them. Each model here asks the vault for the key before a request and rebuilds its SDK client
only when that key differs from the one the client holds (the pattern of
``llm_shared.providers.rotating_client``). A vault that returns no key keeps the current client.

The integration packages are optional imports, so the classes are built on first use.
"""

from __future__ import annotations

from functools import cache
from typing import Any, Dict

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.constant_time import secure_compare
from services.vault_bound_key import resolve_vault_bound

logger = get_logger(__name__)

OPENAI_KEY_ENV = "OPENAI_API_KEY"
ANTHROPIC_KEY_ENV = "ANTHROPIC_API_KEY"


def _config_key(attr: str) -> str:
    """The SSOT fallback key, read fresh each time (``config.llm.<attr>``)."""
    from autobot_shared.ssot_config import config

    return getattr(config.llm, attr, "") or ""


def current_key(env_var: str, config_attr: str) -> str:
    """The vault's key for *env_var*, else the SSOT value; ``""`` when neither holds one."""
    return resolve_vault_bound(env_var, "", _config_key(config_attr), explicit_wins=False)


@cache
def rotating_openai_llm_class() -> type:
    """``llama_index.llms.openai.OpenAI`` whose clients follow the vault key."""
    from llama_index.llms.openai import OpenAI

    class RotatingOpenAI(OpenAI):
        def _follow_key(self) -> None:
            key = current_key(OPENAI_KEY_ENV, "openai_api_key")
            if key and not secure_compare(key, self.api_key):
                self.api_key = key
                self._client = None
                self._aclient = None

        def _get_client(self):
            self._follow_key()
            return super()._get_client()

        def _get_aclient(self):
            self._follow_key()
            return super()._get_aclient()

    return RotatingOpenAI


@cache
def rotating_openai_embedding_class() -> type:
    """``llama_index.embeddings.openai.OpenAIEmbedding`` whose clients follow the vault key."""
    from llama_index.embeddings.openai import OpenAIEmbedding

    class RotatingOpenAIEmbedding(OpenAIEmbedding):
        def _follow_key(self) -> None:
            key = current_key(OPENAI_KEY_ENV, "openai_api_key")
            if key and not secure_compare(key, self.api_key):
                self.api_key = key
                self._client = None
                self._aclient = None

        def _get_client(self):
            self._follow_key()
            return super()._get_client()

        def _get_aclient(self):
            self._follow_key()
            return super()._get_aclient()

    return RotatingOpenAIEmbedding


@cache
def rotating_anthropic_llm_class() -> type:
    """``llama_index.llms.anthropic.Anthropic`` whose clients follow the vault key.

    The Anthropic integration reaches its clients directly, so the key is checked where it builds the
    request kwargs, which every chat and completion call (sync, async and streaming) passes through,
    and before each structured-output call and each tokenizer, which use the clients without it.
    Cloud-hosted (Bedrock, Vertex) clients carry no API key and are left alone.
    """
    import anthropic
    from llama_index.llms.anthropic import Anthropic

    class RotatingAnthropic(Anthropic):
        def _follow_key(self) -> None:
            key = current_key(ANTHROPIC_KEY_ENV, "anthropic_api_key")
            if (
                not key
                or not isinstance(self._client, anthropic.Anthropic)
                or secure_compare(key, self._client.api_key)
            ):
                return
            self._client = self._client.copy(api_key=key)
            self._aclient = self._aclient.copy(api_key=key)

        def _get_all_kwargs(self, **kwargs: Any) -> Dict[str, Any]:
            self._follow_key()
            return super()._get_all_kwargs(**kwargs)

        def structured_predict(self, *args: Any, **kwargs: Any) -> Any:
            self._follow_key()
            return super().structured_predict(*args, **kwargs)

        async def astructured_predict(self, *args: Any, **kwargs: Any) -> Any:
            self._follow_key()
            return await super().astructured_predict(*args, **kwargs)

        def stream_structured_predict(self, *args: Any, **kwargs: Any) -> Any:
            self._follow_key()
            return super().stream_structured_predict(*args, **kwargs)

        async def astream_structured_predict(self, *args: Any, **kwargs: Any) -> Any:
            self._follow_key()
            return await super().astream_structured_predict(*args, **kwargs)

        @property
        def tokenizer(self) -> Any:
            self._follow_key()
            return super().tokenizer

    return RotatingAnthropic


def new_openai_llm(model: str, timeout: float):
    """A vault-following OpenAI LLM holding the current key."""
    return rotating_openai_llm_class()(
        model=model, api_key=current_key(OPENAI_KEY_ENV, "openai_api_key"), timeout=timeout
    )


def new_anthropic_llm(model: str, timeout: float):
    """A vault-following Anthropic LLM holding the current key."""
    return rotating_anthropic_llm_class()(
        model=model, api_key=current_key(ANTHROPIC_KEY_ENV, "anthropic_api_key"), timeout=timeout
    )


def new_openai_embedding(model_name: str):
    """A vault-following OpenAI embedding model holding the current key."""
    return rotating_openai_embedding_class()(model=model_name, api_key=current_key(OPENAI_KEY_ENV, "openai_api_key"))
