# AutoBot Backend - FastAPI Application (#1809, #1836)
# python:${PYTHON_VERSION}-slim-bookworm base — eliminates deadsnakes PPA cold build overhead (#6213)
# PYTHON_VERSION build ARG keeps the interpreter minor in one place so a 3.14 bump
# only changes one value and the COPY site-packages path tracks it (#13842, #9949 —
# the pattern docker/slm/Dockerfile already used; this file hardcoded 3.14 three
# times instead).
#
# AutoBot - AI-Powered Automation Platform
# Copyright (c) 2025 mrveiss
# Author: mrveiss

# ---- Dependencies stage ----
ARG PYTHON_VERSION=3.14
FROM python:${PYTHON_VERSION}-slim-bookworm AS deps

ENV DEBIAN_FRONTEND=noninteractive
WORKDIR /app

# apt retries, an index failure is fatal at `apt-get update` (#16291), and apt-retry backs off (#21325)
COPY docker/apt/80-autobot-resilience /etc/apt/apt.conf.d/80-autobot-resilience
COPY docker/apt/apt-retry /usr/local/bin/apt-retry

# Install build deps
RUN apt-retry apt-get update && apt-retry apt-get install -y --no-install-recommends \
    build-essential curl git pkgconf \
    libjpeg-dev zlib1g-dev libwebp-dev libtiff-dev libfreetype-dev liblcms2-dev libopenjp2-7-dev \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m pip install --no-cache-dir --upgrade pip setuptools wheel

# Install shared module first (backend depends on it)
COPY autobot_shared/pyproject.toml /app/autobot_shared/pyproject.toml
COPY autobot_shared/ /app/autobot_shared/
RUN python3 -m pip install --no-cache-dir /app/autobot_shared

# Copy root requirements (referenced by backend via -r ../requirements.txt)
COPY requirements.txt /app/requirements-root.txt

# Single source of truth for shared dep versions (#10524). The backend references it via
# `-c ../constraints/shared.txt`, whose relative path is invalid in the flattened image
# layout — so (like `-r ../requirements.txt`) it is stripped below and re-applied by
# absolute path with pip's -c flag, constraining the backend's transitive numpy.
COPY constraints/shared.txt /app/constraints/shared.txt

# Install backend dependencies (filter out local refs, install root deps separately).
# torch/torchvision are excluded from the filtered list and installed explicitly from
# the CPU index at the constraints/shared.txt pair (#19330, #19072; `==` matches `+cpu`).
# Only that pair is read from the file: applying the whole file there also constrains
# torch's own deps (filelock>=4.2.4), which the CPU index does not carry, so resolution
# fails; the PyPI install below applies the full file. The default-PyPI CUDA build
# (libtorch_cuda.so) is never pulled into
# this CPU image (#10251). vLLM + its CUDA stack are no longer default deps; GPU
# deployments add CUDA torch via requirements-gpu-torch.txt and vLLM via
# requirements-gpu.txt, independent of each other (#15162).
COPY autobot-backend/requirements.txt /tmp/requirements.txt
# Audio and speaker-separation libraries (#23661). torchaudio and torchcodec come from the CPU index with
# torch: their PyPI builds expect CUDA libraries this image does not carry.
COPY autobot-backend/requirements-media.txt /tmp/requirements-media.txt
RUN grep -v -E "(autobot.shared|^-r |^-c |^torch(vision)?([[:space:]=<>~!#]|$))" /tmp/requirements.txt \
        > /app/requirements-filtered.txt \
    && python3 -m pip install --no-cache-dir -c /app/constraints/shared.txt -r /app/requirements-root.txt \
    # #11039: download.pytorch.org intermittently drops the TLS handshake
    # (SSLV3_ALERT_HANDSHAKE_FAILURE), failing the whole build on a transient
    # network blip. Retry with backoff, then assert the import so an exhausted
    # loop still fails the build (a bare for-loop exits 0 even if every try failed).
    && for i in 1 2 3 4 5; do \
           python3 -m pip install --no-cache-dir --retries 5 --timeout 120 \
               $(grep -E '^torch(vision|audio|codec)?==' /app/constraints/shared.txt) \
               --index-url https://download.pytorch.org/whl/cpu \
           && break; \
           echo "torch install attempt $i failed (network/TLS); retrying in $((i*10))s..."; \
           sleep $((i*10)); \
       done \
    && python3 -c "import torch, torchvision, torchaudio" \
    && grep -v -E "^-c " /tmp/requirements-media.txt > /app/requirements-media.txt \
    && python3 -m pip install --no-cache-dir -c /app/constraints/shared.txt \
           -r /app/requirements-filtered.txt -r /app/requirements-media.txt


# ---- Production stage ----
FROM python:${PYTHON_VERSION}-slim-bookworm AS production
# Re-declare after FROM so it is in scope for the COPY paths below.
ARG PYTHON_VERSION=3.14

ENV DEBIAN_FRONTEND=noninteractive

# apt retries, an index failure is fatal at `apt-get update` (#16291), and apt-retry backs off (#21325)
COPY docker/apt/80-autobot-resilience /etc/apt/apt.conf.d/80-autobot-resilience
COPY docker/apt/apt-retry /usr/local/bin/apt-retry

# --- claude CLI install (GH#9950) ---
# Replaces the prior unpinned `curl | bash` supply-chain risk with Anthropic's
# official SIGNED apt repository — the same keyring + sources-list + apt-get
# pattern used for `gh` below. apt verifies every package against the Claude Code
# release signing key on every install, so there is no manual sha256 to supply
# and no self-updating-installer hash to chase. The signing key (fingerprint
# 31DD DE24 DDFA B679 F42D 7BD2 BAA9 29FF 1A7E CACE) is the stable trust anchor;
# new releases are just newer signed packages, so the build never fails-closed on
# an upstream installer refresh. apt installs do not auto-update (correct for an
# immutable image — the native curl|bash installer auto-updates in the background).
#
# CLAUDE_CLI_VERSION pins an exact package version for reproducible builds
# (e.g. 2.1.89); leave empty to take the current build from the stable channel.
ARG CLAUDE_CLI_VERSION=""
# #23105: the session workspaces root; compose mounts its volume and sets AUTOBOT_WORKSPACES_DIR to the same path
ARG AUTOBOT_WORKSPACES_DIR=/var/lib/autobot-workspaces
# #23731: where media is decoded; compose mounts a volume there and sets the variable to the same path
ARG AUTOBOT_MEDIA_WORK_DIR=/app/media-work

# Install runtime deps + LLC agent CLIs (GH#9793) from signed apt repos — no
# pipe-to-bash for either CLI. `claude` lands on the system PATH (no HOME
# redirect / symlink needed); the build-time `--version` checks prove both
# resolve, so an install regression fails the build instead of silently
# breaking LLC dispatch.
# #19866: the run-time packages the speech code declares, the same list the ansible backend role installs
COPY autobot-backend/media/audio/system-packages.txt /tmp/system-packages-speech.txt
RUN apt-retry apt-get update && apt-retry apt-get install -y --no-install-recommends \
    curl ca-certificates \
    tesseract-ocr $(grep -vE '^[[:space:]]*(#|$)' /tmp/system-packages-speech.txt) \
    libjpeg62-turbo libwebp7 libwebpdemux2 libwebpmux3 libtiff6 libfreetype6 liblcms2-2 libopenjp2-7 \
    && install -m 0755 -d /etc/apt/keyrings \
    # gh — official GitHub signed apt repo
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
       | tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null \
    && chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
       > /etc/apt/sources.list.d/github-cli.list \
    # claude-code — official Anthropic signed apt repo (stable channel)
    && curl -fsSL https://downloads.claude.ai/keys/claude-code.asc \
       -o /etc/apt/keyrings/claude-code.asc \
    && chmod go+r /etc/apt/keyrings/claude-code.asc \
    && echo "deb [signed-by=/etc/apt/keyrings/claude-code.asc] https://downloads.claude.ai/claude-code/apt/stable stable main" \
       > /etc/apt/sources.list.d/claude-code.list \
    && apt-retry apt-get update \
    && apt-retry apt-get install -y --no-install-recommends gh \
    && if [ -n "$CLAUDE_CLI_VERSION" ]; then \
         apt-retry apt-get install -y --no-install-recommends "claude-code=${CLAUDE_CLI_VERSION}"; \
       else \
         apt-retry apt-get install -y --no-install-recommends claude-code; \
       fi \
    && gh --version \
    && claude --version \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user. Pin uid/gid 999 to match the SLM image (#9905) so the
# shared autobot_secrets volume is owned/readable consistently across services.
RUN groupadd -r --gid 999 autobot && useradd -r --uid 999 -g autobot -d /app autobot

WORKDIR /app

# Copy Python packages from deps stage
COPY --from=deps /usr/local/lib/python${PYTHON_VERSION}/ /usr/local/lib/python${PYTHON_VERSION}/
COPY --from=deps /usr/local/bin/ /usr/local/bin/

# Copy shared module
COPY autobot_shared/ /app/autobot_shared/

# Copy backend source
COPY autobot-backend/ /app/autobot-backend/

# llm_models.yaml ships from the COPY autobot-backend/ above: one registry, same as native (#18884).
# Copy the Docker-only permission ruleset (#17852) into the backend config dir
COPY autobot-infrastructure/shared/config/permission_rules.yaml /app/autobot-backend/config/permission_rules.yaml

# Copy entrypoint script (runs migrations before app start, #9759)
COPY docker/backend/entrypoint.sh /app/entrypoint.sh

# Create required directories (including /opt/autobot for model storage)
# /app/config holds the saved settings: made here so its fresh volume inherits the service user (#23748)
RUN mkdir -p /app/data /app/logs /app/huggingface /app/config "${AUTOBOT_MEDIA_WORK_DIR}" /app/autobot-backend/data /opt/autobot/data \
    # #23105: the session workspaces root, outside the app root, so a fresh volume inherits the service user
    && mkdir -p -m 0700 "${AUTOBOT_WORKSPACES_DIR}" \
    # #23815: the saved worker list lives in the /app/config volume; one from the build context is the entrypoint's seed
    && if [ -f /app/autobot-backend/config/npu_workers.yaml ]; then mv /app/autobot-backend/config/npu_workers.yaml /app/npu_workers.seed.yaml; fi \
    && ln -s /app/config/npu_workers.yaml /app/autobot-backend/config/npu_workers.yaml \
    && chown -R autobot:autobot /app /opt/autobot "${AUTOBOT_WORKSPACES_DIR}" "${AUTOBOT_MEDIA_WORK_DIR}"

# Symlink for legacy import compatibility (database only)
RUN ln -s /app/autobot-backend/database /app/database

USER autobot

# Environment
ENV PYTHONPATH=/app:/app/autobot-backend
# #14544/#14575: the image has no .git and no .env, so
# autobot_shared.paths.project_root() cannot infer the root by walking up
# from /app/autobot_shared/paths.py and raises ProjectRootUndeterminable
# rather than silently guessing /opt/autobot (the live install this image is
# NOT). Tell it explicitly instead of letting it guess.
ENV AUTOBOT_PROJECT_ROOT=/app
ENV AUTOBOT_ENVIRONMENT=production
ENV AUTOBOT_LOG_LEVEL=INFO
# #19316: no AUTOBOT_DEPLOYMENT_MODE -- unset is auto-detect, docker_local in a container.
ENV AUTOBOT_BACKEND_PORT=8001
# #19869: the model cache, a volume in compose, so a recreated container does not download again.
ENV HF_HOME=/app/huggingface

EXPOSE 8001

HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD curl -f http://localhost:8001/api/system/health || exit 1

# Runs Alembic migrations for Postgres-backed user modes, then exec's CMD (#9759)
ENTRYPOINT ["/app/entrypoint.sh"]

CMD ["python3", "-m", "uvicorn", "main:app", \
     "--host", "0.0.0.0", "--port", "8001", \
     "--workers", "1", "--app-dir", "/app/autobot-backend"]
