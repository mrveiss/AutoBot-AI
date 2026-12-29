# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The settings groups split out of ``ssot_config.MiscConfig``, joined into one base.

``ssot_config.py`` is over the file-size ceiling and may not grow, so ``MiscConfig`` inherits this one base
instead of importing each group (#18057, #21685, #22425). Add the next split-out group here.
"""

from autobot_shared.ssot_chat_timeout import ChatTimeoutSettings
from autobot_shared.ssot_codebase_index import CodebaseIndexSettings
from autobot_shared.ssot_file_types import FileTypeSettings
from autobot_shared.ssot_jwt_secret_file import JwtSecretFileSettings
from autobot_shared.ssot_llm_sampling import LlmSamplingSettings
from autobot_shared.ssot_slm_admin import SlmAdminSettings
from autobot_shared.ssot_tracing_settings import TracingSettings
from autobot_shared.ssot_vnc import VncSettings
from autobot_shared.ssot_web_research import WebResearchLimitSettings


class MiscSplitSettings(
    CodebaseIndexSettings,
    TracingSettings,
    SlmAdminSettings,
    JwtSecretFileSettings,
    LlmSamplingSettings,
    ChatTimeoutSettings,
    WebResearchLimitSettings,
    FileTypeSettings,
    VncSettings,
):
    """The ``config.misc`` fields defined outside ``ssot_config.py``."""
