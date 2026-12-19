# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pending credential names and the frozen offender baseline for ``external_credential_env_reads_22636_test`` (#23408).

SHRINK-ONLY. A row is removed in the PR that moves its read onto the vault resolver, never added to. A name moves
from ``PENDING_CREDENTIAL_NAMES`` into ``services.provider_key_names`` when its family vaults it.
"""

from __future__ import annotations

#: External credential names not yet in ``VAULT_RESOLVED_CREDENTIAL_NAMES`` -> the family issue that vaults them.
PENDING_CREDENTIAL_NAMES: dict[str, str] = {
    "DEEPGRAM_API_KEY": "#23409",  # speech
    "ASSEMBLYAI_API_KEY": "#23409",  # speech
    "GOOGLE_APPLICATION_CREDENTIALS": "#23409",  # speech (Google STT key-file path)
    "GITHUB_WEBHOOK_SECRET": "#23410",  # code-hosting
    "GH_TOKEN": "#23410",  # code-hosting (ambient fallback, #23214)
    "AWS_ACCESS_KEY_ID": "#23411",  # compute
    "AWS_SECRET_ACCESS_KEY": "#23411",  # compute
    "MODAL_TOKEN_ID": "#23411",  # compute
    "MODAL_TOKEN_SECRET": "#23411",  # compute
    "PAPERCLIP_API_KEY": "#23411",  # compute
    "LANGSMITH_API_KEY": "#23412",  # observability
    "GMAIL_TOKEN_PATH": "#23413",  # file-based
    "ALERT_EMAIL_PASSWORD": "#23414",  # alerting
    "ALERT_SLACK_WEBHOOK_URL": "#23414",  # alerting
}

#: ``"path::NAME" -> read count`` of every production env read of an external credential outside the resolver.
BASELINE: dict[str, int] = {
    "autobot-backend/llc/api/github_webhooks.py::GITHUB_WEBHOOK_SECRET": 1,  # #23410
    "autobot-backend/llm_shared/providers/bedrock.py::AWS_ACCESS_KEY_ID": 1,  # #23411
    "autobot-backend/llm_shared/providers/bedrock.py::AWS_SECRET_ACCESS_KEY": 1,  # #23411
    "autobot-backend/llm_shared/providers/bootstrap.py::AWS_ACCESS_KEY_ID": 1,  # #23411
    "autobot-backend/llm_shared/providers/bootstrap.py::AWS_SECRET_ACCESS_KEY": 1,  # #23411
    "autobot-backend/operator_dashboard/gmail_service.py::GMAIL_TOKEN_PATH": 1,  # #23413
    "autobot-backend/services/execution/modal_backend.py::MODAL_TOKEN_ID": 1,  # #23411
    "autobot-backend/services/execution/modal_backend.py::MODAL_TOKEN_SECRET": 1,  # #23411
    "autobot-backend/voice_processing/providers/cloud/google_provider.py::GOOGLE_APPLICATION_CREDENTIALS": 1,  # #23409
    "autobot-backend/voice_processing/providers/lv/tilde_provider.py::TILDE_API_KEY": 1,  # #23409
    "autobot-slm-backend/scripts/remove_orphaned_node.py::SLM_API_TOKEN": 1,  # #22636 (shape match; SLM CLI script)
    "autobot_shared/paperclip_client.py::PAPERCLIP_API_KEY": 1,  # #23411
}
