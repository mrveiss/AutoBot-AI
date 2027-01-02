# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
NPU Model Manager
Manages AI models optimized for Intel NPU acceleration.

A model is loaded when OpenVINO compiled its file, and only then; nothing stands in for one. The worker turns no model
output into text: it holds no tokenizer for a model and runs no generation loop, so every inference is refused (#24449).

Issue #1944: Implements airllm-style prefetch/overlap I/O pattern using a
ThreadPoolExecutor to load the next model while the current one is executing on
the NPU, overlapping disk I/O and OpenVINO compilation with inference.
"""

import asyncio
import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Optional

try:
    from openvino.runtime import Core

    OPENVINO_AVAILABLE = True
except ImportError:
    OPENVINO_AVAILABLE = False

logger = logging.getLogger(__name__)

# Number of background threads for model loading.
# One thread is sufficient: compilation is a single serialised operation per
# model and we only ever prefetch one model at a time.
_PREFETCH_THREAD_COUNT = 1


class ModelPathRefused(ValueError):
    """A load that names a file outside the model folder (#24440)."""


class ModelNotLoaded(Exception):
    """A model that did not load; ``reason`` is fixed text a caller may be told (#24449)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


#: Why /inference answers with an error for a loaded model.
NO_TEXT = "This worker cannot turn a model's output into text"


class NPUModelManager:
    """
    Manages models optimized for Intel NPU.

    Issue #1944: Overlaps OpenVINO model compilation (CPU-bound / I/O-bound)
    with NPU inference by running compilation in a background ThreadPoolExecutor
    while the current inference request executes.  This mirrors the airllm
    layer-prefetch technique but at model granularity.
    """

    def __init__(self, model_cache_dir: str = "/app/models"):
        self.model_cache_dir = Path(model_cache_dir)
        self.model_cache_dir.mkdir(exist_ok=True)

        self.loaded_models: Dict[str, Dict[str, Any]] = {}
        self.core: Optional["Core"] = None
        self.npu_available: bool = False
        # Whether OpenVINO listed an NPU; None when it gave no list, so that nobody knows (#24126)
        self.npu_present: Optional[bool] = None

        # Issue #1944: Prefetch pipeline state
        self._executor = ThreadPoolExecutor(
            max_workers=_PREFETCH_THREAD_COUNT,
            thread_name_prefix="npu-prefetch",
        )
        # Maps model_id → in-flight Future from the executor
        self._prefetch_futures: Dict[str, Future] = {}
        # Maps model_id → compiled OpenVINO model cached from prefetch
        self._prefetch_cache: Dict[str, Any] = {}

        # Metrics (Issue #1944)
        self._prefetch_hits: int = 0
        self._prefetch_misses: int = 0
        self._total_load_time_saved_ms: float = 0.0

        # What measured() reports (#24126)
        self._started_at: float = time.monotonic()
        self._failed: int = 0

        self._initialize_openvino()

    # ------------------------------------------------------------------
    # OpenVINO initialisation
    # ------------------------------------------------------------------

    def _initialize_openvino(self) -> None:
        """Initialize OpenVINO runtime and detect available devices."""
        if not OPENVINO_AVAILABLE:
            logger.error("OpenVINO not available - NPU acceleration disabled")
            return

        try:
            self.core = Core()
            available_devices = self.core.available_devices
            logger.info("Available OpenVINO devices: %s", available_devices)

            npu_devices = [d for d in available_devices if "NPU" in d]
            self.npu_present = bool(npu_devices)
            if npu_devices:
                self.npu_available = True
                logger.info("NPU devices available: %s", npu_devices)
            else:
                logger.warning("No NPU devices detected - falling back to CPU")
        except Exception as e:
            logger.error("Failed to initialize OpenVINO: %s", e)

    # ------------------------------------------------------------------
    # Device selection
    # ------------------------------------------------------------------

    def get_optimal_device(self) -> str:
        """Return the best available inference device."""
        if self.npu_available:
            return "NPU"
        if self.core and "GPU" in self.core.available_devices:
            return "GPU"
        return "CPU"

    # ------------------------------------------------------------------
    # Synchronous model loading (runs in background thread)
    # Issue #1944: This is the blocking work we overlap with inference.
    # ------------------------------------------------------------------

    def _compile_model_for_device(
        self, model_id: str, model_path: Path, model_config: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Compile an OpenVINO IR model for the target device (thread-pool helper)."""
        device = self.get_optimal_device()
        logger.debug("Compiling %s on %s from %s", model_id, device, model_path)
        compiled = self.core.compile_model(str(model_path), device)
        logger.info("Compiled model %s on %s", model_id, device)
        return {
            "config": model_config,
            "device": device,
            "compiled_model": compiled,
            "loaded_at": time.monotonic(),
            "inference_count": 0,
        }

    def _load_model_sync(self, model_id: str, model_config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Load and compile a model synchronously (called from thread pool).

        Issue #1944: This is the blocking I/O+CPU work that is overlapped with
        NPU inference via the prefetch pipeline.  Raises :class:`ModelNotLoaded`
        when there is nothing to compile it with, or no file to compile.
        """
        if model_config.get("model_path"):  # refused with or without OpenVINO
            self._in_model_dir(model_config["model_path"])

        if not OPENVINO_AVAILABLE or self.core is None:
            raise ModelNotLoaded("OpenVINO is not available on this worker")

        model_path = self._resolve_model_path(model_id, model_config)
        if model_path is None:
            raise ModelNotLoaded("There is no file for this model in the model folder")

        return self._compile_model_for_device(model_id, model_path, model_config)

    def _resolve_model_path(self, model_id: str, model_config: Dict[str, Any]) -> Optional[Path]:
        """
        Locate an OpenVINO IR (.xml) file for model_id.

        Checks (in order):
          1. Explicit ``model_path`` key in model_config.
          2. <model_cache_dir>/<model_id>/model.xml
          3. <model_cache_dir>/<model_id>.xml
        """
        explicit = model_config.get("model_path")
        if explicit:
            p = self._in_model_dir(explicit)
            if p.exists():
                return p
            logger.warning("Explicit model_path not found: %s", p)

        candidates = [
            self.model_cache_dir / model_id / "model.xml",
            self.model_cache_dir / f"{model_id}.xml",
        ]
        for candidate in candidates:
            resolved = self._in_model_dir(candidate)  # the model ID comes from the request too: folder first
            if resolved.exists():
                return resolved

        return None

    def _in_model_dir(self, path: Any) -> Path:
        """*path* resolved, symlinks and ``..`` included, when it lies in the model folder."""
        try:
            resolved = Path(path).resolve()
            inside = resolved.is_relative_to(self.model_cache_dir.resolve())
        except (TypeError, ValueError, OSError) as e:
            raise ModelPathRefused("not a path") from e
        if not inside:
            raise ModelPathRefused("outside the model folder")
        return resolved

    # ------------------------------------------------------------------
    # Async public API
    # ------------------------------------------------------------------

    async def prefetch_model(self, model_id: str, model_config: Dict[str, Any]) -> None:
        """
        Issue #1944: Start loading model_id in the background without waiting.

        Call this at the start of the *previous* inference so that compilation
        overlaps with NPU execution time.  If the model is already loaded or a
        prefetch is in-flight, this is a no-op.
        """
        if model_id in self.loaded_models:
            logger.debug("prefetch_model: %s already loaded, skipping", model_id)
            return
        if model_id in self._prefetch_futures:
            logger.debug("prefetch_model: %s already in-flight, skipping", model_id)
            return

        logger.debug("Prefetching model %s in background", model_id)
        future = self._executor.submit(self._load_model_sync, model_id, model_config)
        self._prefetch_futures[model_id] = future

    async def load_model(self, model_id: str, model_config: Dict[str, Any]) -> bool:
        """
        Load a model for NPU inference, using prefetch cache when available.

        Issue #1944: If a background prefetch for this model is in-flight or
        complete, we await it rather than starting a new compilation.  This
        converts what would be a serial load-then-infer into an overlapped
        pipeline.  Raises :class:`ModelNotLoaded` or :class:`ModelPathRefused`.
        """
        if model_id in self.loaded_models:
            logger.info("Model %s already loaded", model_id)
            return True

        try:
            entry = await self._resolve_model_entry(model_id, model_config)
            self.loaded_models[model_id] = entry
            logger.info("Loaded model %s on device %s", model_id, entry["device"])
            return True
        except (ModelNotLoaded, ModelPathRefused):
            raise  # what the server answers with
        except Exception as e:
            logger.error("Failed to load model %s: %s", model_id, e)
            raise ModelNotLoaded("The model could not be compiled") from e

    async def _await_prefetch_future(self, model_id: str, future: "Future[Dict[str, Any]]") -> Dict[str, Any]:
        """
        Await an in-flight prefetch Future without blocking the event loop.

        Issue #1944: Wraps future.result() in run_in_executor so waiting for
        an in-progress compilation does not stall the asyncio event loop.
        Returns the compiled model entry and records a prefetch hit.
        """
        if future.done():
            self._prefetch_hits += 1
            logger.debug(
                "Prefetch HIT for %s (hits=%d misses=%d)",
                model_id,
                self._prefetch_hits,
                self._prefetch_misses,
            )
            return future.result()

        t0 = time.monotonic()
        loop = asyncio.get_event_loop()
        entry = await loop.run_in_executor(None, future.result)
        wait_ms = (time.monotonic() - t0) * 1000
        self._prefetch_hits += 1
        logger.debug(
            "Prefetch PARTIAL HIT for %s (waited %.1f ms, hits=%d misses=%d)",
            model_id,
            wait_ms,
            self._prefetch_hits,
            self._prefetch_misses,
        )
        return entry

    async def _resolve_model_entry(self, model_id: str, model_config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Return a compiled model entry, honouring in-flight prefetch futures.

        Issue #1944: Uses the prefetch pipeline when available, otherwise falls
        back to a direct compilation in the thread pool (miss path).
        """
        if model_id in self._prefetch_futures:
            future = self._prefetch_futures.pop(model_id)
            return await self._await_prefetch_future(model_id, future)

        # Miss path: submit compilation now and wait for it
        self._prefetch_misses += 1
        t0 = time.monotonic()
        loop = asyncio.get_event_loop()
        entry = await loop.run_in_executor(self._executor, self._load_model_sync, model_id, model_config)
        load_ms = (time.monotonic() - t0) * 1000
        logger.debug(
            "Prefetch MISS for %s (load took %.1f ms, hits=%d misses=%d)",
            model_id,
            load_ms,
            self._prefetch_hits,
            self._prefetch_misses,
        )
        return entry

    async def unload_model(self, model_id: str) -> bool:
        """Unload a model and any pending prefetch to free memory."""
        try:
            # Cancel/drain any in-flight prefetch for this model
            if model_id in self._prefetch_futures:
                future = self._prefetch_futures.pop(model_id)
                # The Future cannot be cancelled once running but we discard it
                future.cancel()
                logger.debug("Discarded prefetch future for %s", model_id)

            self._prefetch_cache.pop(model_id, None)

            if model_id in self.loaded_models:
                del self.loaded_models[model_id]
                logger.info("Unloaded model %s", model_id)
                return True

            logger.warning("Model %s not loaded", model_id)
            return False
        except Exception as e:
            logger.error("Failed to unload model %s: %s", model_id, e)
            return False

    # ------------------------------------------------------------------
    # Inference
    # ------------------------------------------------------------------

    async def inference(self, model_id: str) -> Dict[str, Any]:
        """The reason there is no answer, which the server gives as an error; counted as a failed request."""
        self._failed += 1
        if model_id not in self.loaded_models:
            return {"error": f"Model {model_id} not loaded"}
        return {"error": NO_TEXT}

    # ------------------------------------------------------------------
    # Status and metrics
    # ------------------------------------------------------------------

    def get_model_status(self) -> Dict[str, Any]:
        """Return status of all loaded models and prefetch pipeline metrics."""
        return {
            "npu_available": self.npu_available,
            "optimal_device": self.get_optimal_device(),
            "loaded_models": {
                model_id: {
                    "device": info["device"],
                    "inference_count": info["inference_count"],
                    "loaded_at": info["loaded_at"],
                }
                for model_id, info in self.loaded_models.items()
            },
            "available_devices": (self.core.available_devices if self.core else []),
            "prefetch": self._get_prefetch_metrics(),
        }

    def device_in_use(self) -> Optional[str]:
        """The device a loaded model was compiled for, or None while there is no such model."""
        return next((m["device"] for m in self.loaded_models.values() if m["compiled_model"] is not None), None)

    def measured(self) -> Dict[str, float]:
        """Only what this process counted; it answers no inference, so it has no time to report (#24126, #24449)."""
        return {
            "inference_count": 0,
            "failed_count": self._failed,
            "uptime_seconds": round(time.monotonic() - self._started_at, 1),
        }

    def _get_prefetch_metrics(self) -> Dict[str, Any]:
        """Return Issue #1944 prefetch pipeline metrics."""
        total = self._prefetch_hits + self._prefetch_misses
        hit_rate = round(self._prefetch_hits / total, 3) if total > 0 else 0.0
        return {
            "hits": self._prefetch_hits,
            "misses": self._prefetch_misses,
            "hit_rate": hit_rate,
            "in_flight_prefetches": len(self._prefetch_futures),
            "total_load_time_saved_ms": round(self._total_load_time_saved_ms, 1),
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def cleanup(self) -> None:
        """Shutdown executor, drain prefetch futures, and unload all models."""
        # Drain in-flight prefetch futures so threads terminate cleanly
        for model_id, future in list(self._prefetch_futures.items()):
            future.cancel()
            logger.debug("Cancelled prefetch future for %s during cleanup", model_id)
        self._prefetch_futures.clear()
        self._prefetch_cache.clear()

        self._executor.shutdown(wait=False)
        logger.debug("ThreadPoolExecutor shut down")

        for model_id in list(self.loaded_models.keys()):
            await self.unload_model(model_id)

        logger.info("NPU Model Manager cleaned up")
