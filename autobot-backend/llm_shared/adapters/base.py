# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Adapter Base - Abstract base class for pluggable LLM backend adapters.

Issue #1403: Formal adapter registry for LLM backends.
Each adapter implements execute, test_environment, list_models,
and optionally session_codec for persistent conversations.
"""

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Protocol, runtime_checkable

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure

from ..models import LLMRequest, LLMResponse

logger = get_logger(__name__)


class DiagnosticLevel(str, Enum):
    """Severity level for environment diagnostics."""

    INFO = "info"
    WARN = "warn"
    ERROR = "error"


@dataclass
class DiagnosticMessage:
    """A single diagnostic finding from test_environment."""

    level: DiagnosticLevel
    message: str
    details: Dict[str, Any] | None = None


@dataclass
class EnvironmentTestResult:
    """Result of adapter self-diagnosis."""

    healthy: bool
    adapter_type: str
    diagnostics: List[DiagnosticMessage] = field(default_factory=list)
    models_available: List[str] = field(default_factory=list)
    response_time: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        """Serialize for API responses."""
        return {
            "healthy": self.healthy,
            "adapter_type": self.adapter_type,
            "diagnostics": [
                {
                    "level": d.level.value,
                    "message": d.message,
                    "details": d.details or {},
                }
                for d in self.diagnostics
            ],
            "models_available": self.models_available,
            "response_time": self.response_time,
            "metadata": self.metadata,
        }


@dataclass
class AdapterConfig:
    """Configuration for an adapter instance."""

    adapter_type: str
    enabled: bool = True
    priority: int = 0
    settings: Dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class SessionCodec(Protocol):
    """Optional protocol for session state serialization."""

    def serialize(self, session_state: Dict[str, Any]) -> bytes:
        """Serialize session state to bytes."""
        ...

    def deserialize(self, data: bytes) -> Dict[str, Any]:
        """Deserialize bytes back to session state."""
        ...


class AdapterBase(ABC):
    """
    Abstract base class for LLM backend adapters.

    Each backend (Ollama, AI Stack, OpenAI, etc.) implements this
    interface for execution, health checking, model discovery,
    and optional session management.
    """

    def __init__(self, adapter_type: str, config: AdapterConfig | None = None):
        self.adapter_type = adapter_type
        self.config = config or AdapterConfig(adapter_type=adapter_type)
        self._session_codec: SessionCodec | None = None

    def _explicit_key(self):
        """Explicitly configured API key, if any."""
        return self.config.settings.get("api_key")

    @abstractmethod
    async def execute(self, request: LLMRequest) -> LLMResponse:
        """Execute an LLM call with full context."""

    @abstractmethod
    async def test_environment(self) -> EnvironmentTestResult:
        """Self-diagnose connectivity, auth, and model availability."""

    @abstractmethod
    async def list_models(self) -> List[str]:
        """Discover available models dynamically."""

    @property
    def session_codec(self) -> SessionCodec | None:
        """Optional session state codec for persistent conversations."""
        return self._session_codec

    @session_codec.setter
    def session_codec(self, codec: SessionCodec | None) -> None:
        self._session_codec = codec

    @property
    def is_enabled(self) -> bool:
        """Whether this adapter is enabled."""
        return self.config.enabled

    async def cleanup(self) -> None:
        """Release resources held by this adapter. Override if needed."""


class ProviderAdapter(AdapterBase):
    """An adapter that hands inference to a canonical provider and diagnoses it (#1403, #24526).

    A subclass names the vendor, builds the provider and resolves the key; it overrides the
    check or the verdict only where its vendor differs.
    """

    vendor: str  # the vendor's name as diagnostics show it

    def __init__(self, adapter_type: str, config: AdapterConfig | None = None):
        super().__init__(adapter_type, config)
        self._provider = None

    @abstractmethod
    def _make_provider(self, settings: Dict[str, Any]) -> Any:
        """Construct the canonical provider."""

    @abstractmethod
    def _resolved_api_key(self) -> str | None:
        """Explicit key, else the vault/config key (single key-resolution path)."""

    def _static_models(self) -> List[str] | None:
        """Models to answer with when discovery fails; None lets the failure through."""
        return None

    def _ensure_provider(self) -> Any:
        """Lazily construct the canonical provider."""
        if self._provider is None:
            explicit = self._explicit_key()  # explicit wins; else the provider reads the vault on use (#22628)
            self._provider = self._make_provider({"api_key": explicit} if explicit else {})
        return self._provider

    async def execute(self, request: LLMRequest) -> LLMResponse:
        """Execute the LLM call via the provider."""
        provider = self._ensure_provider()
        return await provider.chat_completion(request)

    async def list_models(self) -> List[str]:
        """The vendor's models, as the provider discovers them."""
        try:
            return await self._ensure_provider().list_models()
        except Exception as exc:
            fallback = self._static_models()
            if fallback is None:
                raise
            logger.debug("%s model discovery failed: %s", self.vendor, describe_failure(exc))
            return fallback

    async def _check(self, provider: Any) -> tuple[List[str], DiagnosticMessage]:
        """Ask the vendor something; return the models it named and what to report."""
        models = await provider.list_models()
        return models, DiagnosticMessage(level=DiagnosticLevel.INFO, message=f"Found {len(models)} models")

    async def _verdict(self, diagnostics: List[DiagnosticMessage], models: List[str]) -> tuple[bool, List[str]]:
        """Whether the adapter is healthy, and the models to report."""
        healthy = not any(d.level == DiagnosticLevel.ERROR for d in diagnostics)
        return healthy, models or await self.list_models()

    async def test_environment(self) -> EnvironmentTestResult:
        """Test the vendor's API connectivity."""
        start = time.time()
        if not self._resolved_api_key():
            missing = DiagnosticMessage(level=DiagnosticLevel.ERROR, message=f"{self.vendor} API key not configured")
            return EnvironmentTestResult(
                healthy=False,
                adapter_type=self.adapter_type,
                diagnostics=[missing],
                response_time=time.time() - start,
            )

        diagnostics = [DiagnosticMessage(level=DiagnosticLevel.INFO, message="API key configured")]
        models: List[str] = []
        try:
            models, finding = await self._check(self._ensure_provider())
            diagnostics.append(finding)
        except Exception as exc:  # Issue #3866: log so server-side errors are visible
            logger.warning("%s.test_environment() failed: %s", type(self).__name__, describe_failure(exc))
            diagnostics.append(DiagnosticMessage(level=DiagnosticLevel.ERROR, message="API call failed"))

        elapsed = time.time() - start
        healthy, available = await self._verdict(diagnostics, models)
        return EnvironmentTestResult(
            healthy=healthy,
            adapter_type=self.adapter_type,
            diagnostics=diagnostics,
            models_available=available,
            response_time=elapsed,
        )


__all__ = [
    "AdapterBase",
    "ProviderAdapter",
    "AdapterConfig",
    "DiagnosticLevel",
    "DiagnosticMessage",
    "EnvironmentTestResult",
    "SessionCodec",
]
