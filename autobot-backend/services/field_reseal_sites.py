# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every place a field-sealed (``fe1.``) credential is stored, and who seals it (#20744).

Rotating ``AUTOBOT_SECRETS_ROOT_KEY`` re-wraps vault grants only, so a value sealed straight under the
root-derived field key stops opening. This registry is what the re-seal proposal lists and what the
post-approval handler walks. ``SEALER_CALLS`` pins how many seal calls each production file makes; a test
(``field_reseal_sites_test.py``) scans the tree and fails when a call appears that is not listed here, so a
new store site cannot be added without being registered for re-sealing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from services.telegram_bot_service import TELEGRAM_BOT_TOKEN_KEY, TELEGRAM_WEBHOOK_SECRET_KEY
from services.whatsapp_service import (
    WHATSAPP_ACCESS_TOKEN_KEY,
    WHATSAPP_APP_SECRET_KEY,
    WHATSAPP_VERIFY_TOKEN_KEY,
)

STORE_REDIS = "redis"
STORE_DB = "db"
STORE_SLM_DB = "slm-db"

#: Production files that call a seal function, to how many calls each makes (repo-relative paths).
SEALER_CALLS: Mapping[str, int] = {
    "autobot-backend/llc/sync/outbound_sync.py": 1,
    "autobot-backend/services/telegram_bot_service.py": 2,
    "autobot-backend/services/whatsapp_service.py": 1,
    "autobot-slm-backend/scripts/encrypt_sso_secrets.py": 1,
}


@dataclass(frozen=True)
class FieldSite:
    """One stored credential (or one column of them): where it lives and whether this backend can re-seal it."""

    name: str
    store: str
    location: str
    sealer: str
    reseal_note: str = ""  # non-empty: this backend cannot re-seal it, and why

    @property
    def resealable(self) -> bool:
        return not self.reseal_note


_REDIS_SEALERS = {
    "telegram": "autobot-backend/services/telegram_bot_service.py",
    "whatsapp": "autobot-backend/services/whatsapp_service.py",
}
_PM_SEALER = "autobot-backend/llc/sync/outbound_sync.py"
_SLM_NOTE = "stored in the SLM database, which this backend does not hold; the SLM re-seals it under its own approval"

FIELD_SITES: tuple[FieldSite, ...] = (
    FieldSite("company_pm_config", STORE_DB, "organizations.external_pm_config", _PM_SEALER),
    FieldSite("telegram_bot_token", STORE_REDIS, TELEGRAM_BOT_TOKEN_KEY, _REDIS_SEALERS["telegram"]),
    FieldSite("telegram_webhook_secret", STORE_REDIS, TELEGRAM_WEBHOOK_SECRET_KEY, _REDIS_SEALERS["telegram"]),
    FieldSite("whatsapp_access_token", STORE_REDIS, WHATSAPP_ACCESS_TOKEN_KEY, _REDIS_SEALERS["whatsapp"]),
    FieldSite("whatsapp_app_secret", STORE_REDIS, WHATSAPP_APP_SECRET_KEY, _REDIS_SEALERS["whatsapp"]),
    FieldSite("whatsapp_verify_token", STORE_REDIS, WHATSAPP_VERIFY_TOKEN_KEY, _REDIS_SEALERS["whatsapp"]),
    FieldSite(
        "sso_provider_config",
        STORE_SLM_DB,
        "sso_providers.config",
        "autobot-slm-backend/scripts/encrypt_sso_secrets.py",
        _SLM_NOTE,
    ),
)


def redis_sites() -> tuple[FieldSite, ...]:
    return tuple(site for site in FIELD_SITES if site.store == STORE_REDIS)


def site_names() -> list[str]:
    """The names of every registered site, resealable or not."""
    return [site.name for site in FIELD_SITES]


def resealable_names() -> list[str]:
    return [site.name for site in FIELD_SITES if site.resealable]
