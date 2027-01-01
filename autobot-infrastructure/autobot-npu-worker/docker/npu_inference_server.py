# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
NPU Inference Server
FastAPI server for high-performance NPU inference
"""

import logging
import os
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

import structlog
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from npu_model_manager import ModelNotLoaded, ModelPathRefused, NPUModelManager
from pydantic import BaseModel, Field

# Configure structured logging
structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.JSONRenderer(),
    ],
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    wrapper_class=structlog.stdlib.BoundLogger,
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger()

# The task types this worker takes: none. It makes no vectors (#24440) and no text (#24449).
TASK_TYPES: List[str] = []

# Global model manager
model_manager: Optional[NPUModelManager] = None


async def _load_at_start(model_id: str) -> None:
    """A configured model that does not load is logged and left out; the worker starts."""
    try:
        await model_manager.load_model(model_id, {"auto_load": True})
    except (ModelNotLoaded, ModelPathRefused) as e:
        logger.error("A model was not loaded at start", model_id=model_id, reason=str(e))


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan management"""
    global model_manager

    # Startup
    logger.info("Starting NPU Inference Server")
    model_manager = NPUModelManager()

    # Load default models if configured
    default_models = os.getenv("NPU_DEFAULT_MODELS", "").split(",")
    for model_id in default_models:
        if model_id.strip():
            await _load_at_start(model_id.strip())

    logger.info("NPU Inference Server started")

    yield

    # Shutdown
    logger.info("Shutting down NPU Inference Server")
    if model_manager:
        await model_manager.cleanup()
    logger.info("NPU Inference Server stopped")


# Create FastAPI app
app = FastAPI(
    title="AutoBot NPU Inference Server",
    description="High-performance AI inference using Intel NPU",
    version="1.0.0",
    lifespan=lifespan,
)


# #16428 review: FastAPI's default 422 body echoes the submitted payload
# verbatim (Pydantic v2 puts it in each error's "input"/"ctx"). Duplicated
# from autobot_shared.fastapi_validation_handlers.register_validation_error_handlers
# rather than imported: this container ships its own dependency set
# (requirements-npu.txt) with no autobot_shared on the image.
@app.exception_handler(RequestValidationError)
async def _validation_error_without_input(request: Request, exc: RequestValidationError) -> JSONResponse:
    safe_errors = [
        {"loc": list(e.get("loc", [])), "msg": e.get("msg", ""), "type": e.get("type", "")} for e in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": safe_errors})


# Request/Response Models
class InferenceRequest(BaseModel):
    model_id: str
    input_text: str
    max_tokens: Optional[int] = 512
    temperature: Optional[float] = 0.7
    top_p: Optional[float] = 0.9


class ModelLoadRequest(BaseModel):
    model_id: str
    # Sent as "model_config", a name pydantic keeps for itself: a field of that name is dropped without a word
    load_config: Dict[str, Any] = Field(default_factory=dict, alias="model_config")


class HealthResponse(BaseModel):
    status: str
    npu_available: bool
    loaded_models: List[str]
    task_types: List[str]
    optimal_device: str
    # The names are those of autobot_shared/npu_worker_report.py, which is not on this image.
    npu_present: Optional[bool]
    device: Optional[str] = None
    measured: Dict[str, float]


# API Endpoints
@app.get("/health", response_model=HealthResponse)
async def health_check():
    """Health check endpoint"""
    if not model_manager:
        raise HTTPException(status_code=503, detail="Model manager not initialized")

    status = model_manager.get_model_status()

    return HealthResponse(
        status="healthy",
        npu_available=status["npu_available"],
        loaded_models=list(status["loaded_models"]),
        task_types=TASK_TYPES,
        optimal_device=status["optimal_device"],
        npu_present=model_manager.npu_present,
        device=model_manager.device_in_use(),
        measured=model_manager.measured(),
    )


@app.get("/models")
async def list_models():
    """List loaded models and their status"""
    if not model_manager:
        raise HTTPException(status_code=503, detail="Model manager not initialized")

    return model_manager.get_model_status()


@app.post("/models/load")
async def load_model(request: ModelLoadRequest):
    """Load a model for inference"""
    if not model_manager:
        raise HTTPException(status_code=503, detail="Model manager not initialized")

    try:
        await model_manager.load_model(request.model_id, request.load_config)
    except ModelNotLoaded as e:
        raise HTTPException(status_code=500, detail=e.reason) from e
    except ModelPathRefused as e:
        logger.warning("Refused a model load", model_id=request.model_id, reason=str(e))
        raise HTTPException(status_code=400, detail="A model file is loaded from the model folder only") from e

    return {"status": "success", "model_id": request.model_id}


@app.delete("/models/{model_id}")
async def unload_model(model_id: str):
    """Unload a model to free memory"""
    if not model_manager:
        raise HTTPException(status_code=503, detail="Model manager not initialized")

    success = await model_manager.unload_model(model_id)

    if success:
        return {"status": "success", "model_id": model_id}
    else:
        raise HTTPException(status_code=404, detail=f"Model {model_id} not found")


@app.post("/inference")
async def run_inference(request: InferenceRequest):
    """Always an error: this worker has no way to make text, and it invents none (#24449)."""
    if not model_manager:
        raise HTTPException(status_code=503, detail="Model manager not initialized")

    result = await model_manager.inference(request.model_id)
    raise HTTPException(status_code=500, detail=result["error"])


@app.get("/config/logging")
async def read_log_level():
    """The level this worker logs at."""
    return {"level": logging.getLevelName(logging.getLogger().getEffectiveLevel())}


@app.put("/config/logging")
async def refuse_log_level_change():
    """This worker checks no caller, so nobody changes its log level over the network (#24450)."""
    raise HTTPException(status_code=403, detail="This worker checks no caller, so its log level cannot be changed")


@app.get("/devices")
async def list_devices():
    """List available OpenVINO devices"""
    if not model_manager:
        raise HTTPException(status_code=503, detail="Model manager not initialized")

    status = model_manager.get_model_status()

    return {
        "available_devices": status["available_devices"],
        "npu_available": status["npu_available"],
        "optimal_device": status["optimal_device"],
    }


@app.get("/")
async def root():
    """Root endpoint"""
    return {
        "service": "AutoBot NPU Inference Server",
        "version": "1.0.0",
        "description": "High-performance AI inference using Intel NPU",
    }


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("NPU_WORKER_BIND_HOST") or os.getenv("NPU_WORKER_HOST", "0.0.0.0")
    # This image has no autobot_shared, so the default is a copy of the NPU_WORKER_PORT entry in the env
    # registry, held equal by the env-forks guard (check_env_forks).
    port = int(os.getenv("NPU_WORKER_PORT", 8081))
    workers = int(os.getenv("NPU_WORKER_WORKERS", 1))

    # TLS Configuration - Issue #725 Phase 5
    tls_enabled = os.getenv("NPU_WORKER_TLS_ENABLED", "false").lower() == "true"
    ssl_keyfile = None
    ssl_certfile = None

    if tls_enabled:
        # The node's flat cert dir. This image has no autobot_shared, so the default is a copy of
        # env_registry_tls.DEFAULT_TLS_REMOTE_CERT_DIR pinned by the env-forks guard and #19317's test.
        cert_dir = os.getenv("AUTOBOT_TLS_REMOTE_CERT_DIR", "/etc/autobot/certs")
        ssl_keyfile = os.path.join(cert_dir, "server-key.pem")
        ssl_certfile = os.path.join(cert_dir, "server-cert.pem")
        port = int(os.getenv("NPU_WORKER_TLS_PORT", "8444"))
        logger.info("TLS enabled - using HTTPS on port %s", port)

    uvicorn_config = {
        "app": app,
        "host": host,
        "port": port,
        "workers": workers,
        "log_level": "info",
    }

    if tls_enabled and ssl_keyfile and ssl_certfile:
        uvicorn_config["ssl_keyfile"] = ssl_keyfile
        uvicorn_config["ssl_certfile"] = ssl_certfile

    uvicorn.run(**uvicorn_config)
