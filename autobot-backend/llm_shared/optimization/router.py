# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Optimization Router - Provider-aware optimization strategy routing.

Routes optimization strategies based on provider type. Local providers get
GPU-level optimizations while cloud providers get API-level optimizations.

Issue #717: Efficient Inference Design implementation.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Set

from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import model_config
from constants.ttl_constants import TTL_5_MINUTES

from ..types import ProviderType

logger = get_logger(__name__)


class LLMServingOptimizationCategory(Enum):
    """Categories of optimization strategies."""

    # GPU/Local-only optimizations
    SPECULATIVE_DECODING = "speculative_decoding"
    FLASH_ATTENTION = "flash_attention"
    CUDA_GRAPHS = "cuda_graphs"
    MEDUSA_HEADS = "medusa_heads"
    QUANTIZATION = "quantization"
    KV_CACHE_OPTIMIZATION = "kv_cache_optimization"
    CONTINUOUS_BATCHING = "continuous_batching"
    PREFIX_CACHING = "prefix_caching"

    # Cloud/API-level optimizations
    CONNECTION_POOLING = "connection_pooling"
    API_REQUEST_BATCHING = "api_request_batching"
    RETRY_WITH_BACKOFF = "retry_with_backoff"
    RATE_LIMIT_HANDLING = "rate_limit_handling"

    # Universal optimizations (both local and cloud)
    RESPONSE_CACHING = "response_caching"
    PROMPT_COMPRESSION = "prompt_compression"
    REQUEST_DEDUPLICATION = "request_deduplication"


@dataclass
class OptimizationConfig:
    """Configuration for optimization strategies."""

    # Speculation settings
    speculation_enabled: bool = False
    speculation_draft_model: str = ""
    speculation_num_tokens: int = 5
    speculation_use_ngram: bool = False

    # Quantization settings
    quantization_enabled: bool = False
    quantization_type: str = "none"  # none, int8, int4, gptq, awq

    # Cloud settings
    connection_pool_size: int = 100
    batch_window_ms: int = 50
    max_batch_size: int = 10
    retry_max_attempts: int = model_config.MAX_RETRIES  # LLM retry budget (#19730)

    # Prompt compression
    prompt_compression_enabled: bool = True
    prompt_compression_ratio: float = 0.7

    # Response caching
    cache_enabled: bool = True
    cache_l1_size: int = config.misc.cache_l1_size  # #19730
    cache_l2_ttl: int = TTL_5_MINUTES


class OptimizationRouter:
    """
    Route optimization strategies based on provider type.

    Local providers (Ollama, vLLM) get GPU-level optimizations like speculative
    decoding, FlashInfer, and quantization. Cloud providers (OpenAI, Anthropic)
    get API-level optimizations like connection pooling and request batching.
    """

    # Optimizations that only apply to local/GPU-based inference
    LOCAL_ONLY_OPTIMIZATIONS: Set[LLMServingOptimizationCategory] = {
        LLMServingOptimizationCategory.SPECULATIVE_DECODING,
        LLMServingOptimizationCategory.FLASH_ATTENTION,
        LLMServingOptimizationCategory.CUDA_GRAPHS,
        LLMServingOptimizationCategory.MEDUSA_HEADS,
        LLMServingOptimizationCategory.QUANTIZATION,
        LLMServingOptimizationCategory.KV_CACHE_OPTIMIZATION,
        LLMServingOptimizationCategory.CONTINUOUS_BATCHING,
        LLMServingOptimizationCategory.PREFIX_CACHING,
    }

    # Optimizations that only apply to cloud API providers
    CLOUD_ONLY_OPTIMIZATIONS: Set[LLMServingOptimizationCategory] = {
        LLMServingOptimizationCategory.CONNECTION_POOLING,
        LLMServingOptimizationCategory.API_REQUEST_BATCHING,
        LLMServingOptimizationCategory.RETRY_WITH_BACKOFF,
        LLMServingOptimizationCategory.RATE_LIMIT_HANDLING,
    }

    # Optimizations that apply to all providers
    UNIVERSAL_OPTIMIZATIONS: Set[LLMServingOptimizationCategory] = {
        LLMServingOptimizationCategory.RESPONSE_CACHING,
        LLMServingOptimizationCategory.PROMPT_COMPRESSION,
        LLMServingOptimizationCategory.REQUEST_DEDUPLICATION,
    }

    # Provider classification
    LOCAL_PROVIDERS: Set[ProviderType] = {
        ProviderType.OLLAMA,
        ProviderType.VLLM,
        ProviderType.TRANSFORMERS,
        ProviderType.LOCAL,
    }

    CLOUD_PROVIDERS: Set[ProviderType] = {
        ProviderType.OPENAI,
        ProviderType.ANTHROPIC,
        ProviderType.HUGGINGFACE,  # the provider of this name calls the hosted inference service
    }

    def __init__(self, config: OptimizationConfig = None):
        """
        Initialize optimization router.

        Args:
            config: Optimization configuration (uses defaults if None)
        """
        self.config = config or OptimizationConfig()
        self._enabled_optimizations: Dict[ProviderType, Set[LLMServingOptimizationCategory]] = {}
        self._initialize_provider_optimizations()

    def _initialize_provider_optimizations(self) -> None:
        """Initialize optimization sets for each provider type."""
        for provider in ProviderType:
            self._enabled_optimizations[provider] = self._get_applicable_optimizations(provider)

    def _get_applicable_optimizations(self, provider: ProviderType) -> Set[LLMServingOptimizationCategory]:
        """
        Get applicable optimizations for a provider type.

        Args:
            provider: The LLM provider type

        Returns:
            Set of applicable optimization categories
        """
        optimizations = set(self.UNIVERSAL_OPTIMIZATIONS)

        if provider in self.LOCAL_PROVIDERS:
            optimizations.update(self.LOCAL_ONLY_OPTIMIZATIONS)
        elif provider in self.CLOUD_PROVIDERS:
            optimizations.update(self.CLOUD_ONLY_OPTIMIZATIONS)

        return optimizations

    def is_local_provider(self, provider: ProviderType) -> bool:
        """Check if provider is a local/GPU-based provider."""
        return provider in self.LOCAL_PROVIDERS

    def is_cloud_provider(self, provider: ProviderType) -> bool:
        """Check if provider is a cloud API provider."""
        return provider in self.CLOUD_PROVIDERS

    def should_apply(self, optimization: LLMServingOptimizationCategory, provider: ProviderType) -> bool:
        """
        Check if an optimization should be applied for a provider.

        Args:
            optimization: The optimization category to check
            provider: The LLM provider type

        Returns:
            True if the optimization applies to this provider
        """
        applicable = optimization in self._enabled_optimizations.get(provider, set())

        # Check config-based enablement
        if applicable:
            applicable = self._is_optimization_enabled(optimization)

        return applicable

    def _is_optimization_enabled(self, optimization: LLMServingOptimizationCategory) -> bool:
        """Check if optimization is enabled in config."""
        config_mapping = {
            LLMServingOptimizationCategory.SPECULATIVE_DECODING: self.config.speculation_enabled,
            LLMServingOptimizationCategory.QUANTIZATION: self.config.quantization_enabled,
            LLMServingOptimizationCategory.PROMPT_COMPRESSION: self.config.prompt_compression_enabled,
            LLMServingOptimizationCategory.RESPONSE_CACHING: self.config.cache_enabled,
        }
        # Default to True for optimizations not in mapping
        return config_mapping.get(optimization, True)

    def get_optimizations(self, provider: ProviderType) -> Set[LLMServingOptimizationCategory]:
        """
        Get all applicable optimizations for a provider.

        Args:
            provider: The LLM provider type

        Returns:
            Set of applicable optimization categories
        """
        return self._enabled_optimizations.get(provider, set())

    def get_enabled_optimizations(self, provider: ProviderType) -> Set[LLMServingOptimizationCategory]:
        """
        Get all enabled optimizations for a provider (respects config).

        Args:
            provider: The LLM provider type

        Returns:
            Set of enabled optimization categories
        """
        applicable = self.get_optimizations(provider)
        return {opt for opt in applicable if self._is_optimization_enabled(opt)}

    def get_optimization_summary(self, provider: ProviderType) -> Dict[str, bool]:
        """
        Get summary of all optimizations and their status for a provider.

        Args:
            provider: The LLM provider type

        Returns:
            Dict mapping optimization name to enabled status
        """
        summary = {}
        for opt in LLMServingOptimizationCategory:
            applicable = opt in self._enabled_optimizations.get(provider, set())
            enabled = applicable and self._is_optimization_enabled(opt)
            summary[opt.value] = enabled
        return summary

    def get_quantization_kwargs(self, model_config: Dict[str, Any] | None = None) -> Dict[str, Any]:
        """Return ``from_pretrained`` kwargs for active quantization config (#1943).

        When ``quantization_enabled`` is True and ``quantization_type`` is not
        "none", delegates to :class:`HfQuantizerWrapper` to produce the correct
        ``BitsAndBytesConfig``, GPTQ, or AWQ kwargs.  Returns an empty dict
        when quantization is disabled.

        Args:
            model_config: Optional model config dict for auto-detection. When
                provided and ``quantization_type`` is "none", attempts to
                detect quantization from the model itself.
        """
        if not self.config.quantization_enabled:
            return {}

        from .hf_quantizer import HfQuantizerWrapper, QuantizationType, QuantizerConfig

        quant_type_str = self.config.quantization_type
        type_map = {
            "int4": QuantizationType.BITSANDBYTES,
            "int8": QuantizationType.BITSANDBYTES,
            "gptq": QuantizationType.GPTQ,
            "awq": QuantizationType.AWQ,
            "none": QuantizationType.NONE,
        }

        quant_type = type_map.get(quant_type_str, QuantizationType.NONE)
        if quant_type == QuantizationType.NONE and model_config:
            wrapper = HfQuantizerWrapper.from_config(model_config)
        else:
            bnb_extra: Dict[str, Any] = {}
            if quant_type_str == "int4":
                bnb_extra = {"load_in_4bit": True}
            elif quant_type_str == "int8":
                bnb_extra = {"load_in_8bit": True}
            cfg = QuantizerConfig(
                quantization_type=quant_type,
                extra_kwargs=bnb_extra,
            )
            wrapper = HfQuantizerWrapper(cfg)

        kwargs = wrapper.preprocess_model()
        logger.info(
            "Quantization kwargs for type=%s: %s",
            quant_type_str,
            list(kwargs.keys()),
        )
        return kwargs

    def log_optimization_status(self, provider: ProviderType) -> None:
        """Log optimization status for debugging."""
        summary = self.get_optimization_summary(provider)
        enabled = [k for k, v in summary.items() if v]
        disabled = [k for k, v in summary.items() if not v]

        logger.info(
            "Optimization status for %s - Enabled: %s, Disabled: %s",
            provider.value,
            enabled,
            disabled,
        )


get_optimization_router = lazy_singleton(OptimizationRouter)


__all__ = [
    "LLMServingOptimizationCategory",
    "OptimizationConfig",
    "OptimizationRouter",
    "get_optimization_router",
]
