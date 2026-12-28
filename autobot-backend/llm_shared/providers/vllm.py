# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
vLLM Provider for AutoBot
High-performance inference for HuggingFace models using vLLM.

Moved from llm_providers/ as part of Phase 2 consolidation (MVA-178 / GH#7637).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import LLMDefaults
from llm_shared.models import VLLM_UNSET_TOP_P, vllm_top_p
from llm_shared.torch_loader import LazyAttr, modules_available

# vLLM imports torch: resolved on first use through the shared loader (#22946).
LLM = LazyAttr("vllm", "LLM")
SamplingParams = LazyAttr("vllm", "SamplingParams")
VLLM_AVAILABLE = modules_available("vllm")

from .chat_template_loader import DEFAULT_TEMPLATE, render_chat_template
from .vllm_engine_args import optimization_engine_args

logger = get_logger(__name__)


def guided_decoding_kwargs(guided_json: Dict[str, Any] | None) -> Dict[str, Any]:
    """Return the ``SamplingParams`` kwargs that enforce *guided_json* (#17305).

    Empty when there is no schema, and empty *with a warning* when the
    installed vLLM exposes no ``GuidedDecodingParams`` -- an engine too old
    for guided decoding must degrade to unconstrained output loudly, not
    silently, because the caller was told the reply would be schema-shaped.
    The import is local for the same reason the ``vllm`` import above is
    guarded: this module is imported in environments without vLLM at all.
    """
    if not guided_json:
        return {}
    try:
        from vllm.sampling_params import GuidedDecodingParams
    except ImportError:
        logger.warning(
            "vLLM guided decoding unavailable (no GuidedDecodingParams in the installed "
            "vllm) -- structured_output cannot be enforced for this request (#17305)"
        )
        return {}
    return {"guided_decoding": GuidedDecodingParams(json=guided_json)}


class VLLMProvider:
    """
    vLLM provider for serving HuggingFace models with high performance.
    Supports local inference with GPU/CPU acceleration.
    """

    def __init__(self, config: Dict[str, Any]):
        if not VLLM_AVAILABLE:
            raise ImportError("vLLM not available. Install with: pip install vllm")

        self.config = config
        self.model_name = config["model"]
        self.llm: LLM | None = None
        self.is_initialized = False

        self.tensor_parallel_size = config.get("tensor_parallel_size", 1)
        self.gpu_memory_utilization = config.get("gpu_memory_utilization", 0.9)
        self.max_model_len = config.get("max_model_len", None)
        self.trust_remote_code = config.get("trust_remote_code", False)
        self.dtype = config.get("dtype", "auto")
        self.enable_chunked_prefill = config.get("enable_chunked_prefill", True)

        logger.info("vLLM provider configured for model: %s", self.model_name)

    async def initialize(self):
        """Initialize the vLLM model."""
        if self.is_initialized:
            return

        try:
            logger.info("Initializing vLLM with model: %s", self.model_name)
            self.llm = await asyncio.get_running_loop().run_in_executor(None, self._create_vllm_instance)
            self.is_initialized = True
            logger.info("vLLM model %s initialized successfully", self.model_name)

        except Exception as e:
            logger.error("Failed to initialize vLLM model: %s", e)
            raise

    def _create_vllm_instance(self) -> LLM:
        """Create vLLM instance (runs in thread)."""
        return LLM(
            model=self.model_name,
            tensor_parallel_size=self.tensor_parallel_size,
            gpu_memory_utilization=self.gpu_memory_utilization,
            max_model_len=self.max_model_len,
            trust_remote_code=self.trust_remote_code,
            dtype=self.dtype,
            enable_chunked_prefill=self.enable_chunked_prefill,
            **optimization_engine_args(self.config),  # prefix caching + speculation (#22809)
        )

    def _format_completion_response(self, output: Any, generation_time: float) -> Dict[str, Any]:
        """Format vLLM output into standardized response dict. Issue #620."""
        generated_text = output.outputs[0].text
        return {
            "message": {"role": "assistant", "content": generated_text.strip()},
            "usage": {
                "prompt_tokens": len(output.prompt_token_ids),
                "completion_tokens": len(output.outputs[0].token_ids),
                "total_tokens": (len(output.prompt_token_ids) + len(output.outputs[0].token_ids)),
            },
            "model": self.model_name,
            "provider": "vllm",
            "generation_time": generation_time,
            "finish_reason": output.outputs[0].finish_reason,
        }

    async def chat_completion(self, messages: List[Dict[str, str]], **kwargs) -> Dict[str, Any]:
        """Generate chat completion using vLLM.

        Accepts ``chat_template`` (str) to select the Jinja2 prompt template
        (chatml/zephyr/vicuna).  Issue #4524: only apply when explicitly set.
        """
        if not self.is_initialized:
            await self.initialize()

        try:
            chat_template = kwargs.pop("chat_template", DEFAULT_TEMPLATE)
            prompt = self._messages_to_prompt(messages, chat_template=chat_template)
            sampling_params = self._create_sampling_params(**kwargs)
            start_time = time.time()

            outputs = await asyncio.get_running_loop().run_in_executor(
                None, self._generate_completion, prompt, sampling_params
            )

            if not outputs:
                raise RuntimeError("No output generated")

            return self._format_completion_response(outputs[0], time.time() - start_time)

        except Exception as e:
            logger.error("vLLM completion error: %s", e)
            raise

    def _generate_completion(self, prompt: str, sampling_params: SamplingParams):
        """Generate completion (runs in thread)."""
        return self.llm.generate([prompt], sampling_params)

    def _messages_to_prompt(self, messages: List[Dict[str, str]], chat_template: str = DEFAULT_TEMPLATE) -> str:
        """Convert messages to a prompt string using a Jinja2 chat template."""
        return render_chat_template(messages, chat_template)

    def _create_sampling_params(self, **kwargs) -> SamplingParams:
        """Create vLLM sampling parameters."""
        return SamplingParams(
            temperature=kwargs.get("temperature", LLMDefaults.DEFAULT_TEMPERATURE),
            max_tokens=kwargs.get("max_tokens", LLMDefaults.CHAT_MAX_TOKENS),
            top_p=vllm_top_p(kwargs.get("top_p", VLLM_UNSET_TOP_P)),
            top_k=kwargs.get("top_k", -1),
            frequency_penalty=kwargs.get("frequency_penalty", 0.0),
            presence_penalty=kwargs.get("presence_penalty", 0.0),
            stop=kwargs.get("stop", None),
            **guided_decoding_kwargs(kwargs.get("guided_json")),
        )

    async def get_model_info(self) -> Dict[str, Any]:
        """Get information about the loaded model."""
        if not self.is_initialized:
            await self.initialize()

        return {
            "model_name": self.model_name,
            "provider": "vllm",
            "tensor_parallel_size": self.tensor_parallel_size,
            "gpu_memory_utilization": self.gpu_memory_utilization,
            "max_model_len": self.max_model_len,
            "dtype": self.dtype,
            "is_initialized": self.is_initialized,
        }

    async def cleanup(self):
        """Clean up vLLM resources.

        In vLLM 0.8+, destroy_model_parallel() was removed from the public API.
        The LLM engine now tears down parallel state in its own __del__ handler.
        """
        if self.llm:
            try:
                del self.llm
                self.llm = None
                self.is_initialized = False
                try:
                    import torch

                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                except (ImportError, RuntimeError):
                    pass
                logger.info("vLLM model %s cleaned up", self.model_name)
            except Exception as e:
                logger.warning("Error during vLLM cleanup: %s", e)


class VLLMModelManager:
    """Manages multiple vLLM models for different tasks."""

    def __init__(self):
        self.models: Dict[str, VLLMProvider] = {}
        self.model_configs: Dict[str, Dict[str, Any]] = {}

    def register_model(self, model_id: str, config: Dict[str, Any]):
        """Register a model configuration."""
        self.model_configs[model_id] = config
        logger.info("Registered vLLM model config: %s", model_id)

    async def load_model(self, model_id: str) -> VLLMProvider:
        """Load a model if not already loaded."""
        if model_id in self.models:
            return self.models[model_id]

        if model_id not in self.model_configs:
            raise ValueError(f"Model {model_id} not registered")

        config = self.model_configs[model_id]
        provider = VLLMProvider(config)
        await provider.initialize()

        self.models[model_id] = provider
        logger.info("Loaded vLLM model: %s", model_id)
        return provider

    async def unload_model(self, model_id: str):
        """Unload a model to free memory."""
        if model_id in self.models:
            await self.models[model_id].cleanup()
            del self.models[model_id]
            logger.info("Unloaded vLLM model: %s", model_id)

    async def get_model(self, model_id: str) -> VLLMProvider:
        """Get a model, loading it if necessary."""
        return await self.load_model(model_id)

    def list_models(self) -> Dict[str, Dict[str, Any]]:
        """List all registered models and their status."""
        return {
            model_id: {
                "config": config,
                "loaded": model_id in self.models,
                "initialized": (self.models[model_id].is_initialized if model_id in self.models else False),
            }
            for model_id, config in self.model_configs.items()
        }

    async def cleanup_all(self):
        """Cleanup all loaded models."""
        for model_id in list(self.models.keys()):
            await self.unload_model(model_id)


RECOMMENDED_MODELS = {
    "phi-3-mini": {
        "model": "microsoft/Phi-3-mini-4k-instruct",
        "tensor_parallel_size": 1,
        "gpu_memory_utilization": 0.8,
        "max_model_len": 4096,
        "trust_remote_code": True,
        "dtype": "hal",
    },
    "llama-3.2-3b": {
        "model": "meta-llama/Llama-3.2-3B-Instruct",
        "tensor_parallel_size": 1,
        "gpu_memory_utilization": 0.9,
        "max_model_len": 8192,
        "trust_remote_code": False,
        "dtype": "hal",
    },
    "codellama-7b": {
        "model": "codellama/CodeLlama-7b-Instruct-h",
        "tensor_parallel_size": 1,
        "gpu_memory_utilization": 0.9,
        "max_model_len": 4096,
        "trust_remote_code": False,
        "dtype": "hal",
    },
    "llama-3.1-8b": {
        "model": "meta-llama/Meta-Llama-3.1-8B-Instruct",
        "tensor_parallel_size": 1,
        "gpu_memory_utilization": 0.9,
        "max_model_len": 8192,
        "trust_remote_code": False,
        "dtype": "half",
    },
}

__all__ = ["VLLMProvider", "VLLMModelManager", "RECOMMENDED_MODELS"]
