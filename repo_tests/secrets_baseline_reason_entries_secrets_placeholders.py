# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Baseline reasons for the Secrets page placeholder labels moved into i18n (#23632).

Kept apart from ``secrets_baseline_reason_entries.py``, which sits near the 600-line ratchet; that
module merges this table into ``SPECIFIC_REASONS``. Depends on nothing, so there is no import cycle.

Each value is an input placeholder the Secrets page shows; its key contains ``password`` or
``secret``, which trips the Secret Keyword denylist. Plain SHA1 of the label reproduces the hash.
"""

from __future__ import annotations

# (locale, hashed_secret, i18n key, the display label)
_LABELS = (
    (
        "de",
        "054713be62802f9eac0026ced46fa9cea77cbc27",  # pragma: allowlist secret
        "secretValuePlaceholder",
        "Geheimen Wert eingeben",  # pragma: allowlist secret
    ),
    (
        "en",
        "8430313129e5f3b7b4ef0ee3734b5e9fa3e1d65a",  # pragma: allowlist secret
        "secretValuePlaceholder",
        "Enter secret value",  # pragma: allowlist secret
    ),
    (
        "es",
        "b4d66940d94970ef87d9e703a16f310adebab6c8",  # pragma: allowlist secret
        "secretValuePlaceholder",
        "Introduce el valor secreto",  # pragma: allowlist secret
    ),
    (
        "es",
        "daf3e05911a522f0079639aaea91be031d65809b",  # pragma: allowlist secret
        "passwordPlaceholder",
        "Introduce la contraseña",  # pragma: allowlist secret
    ),
    (
        "fr",
        "034f249e03b2aa88344456cbeb0a396bd94580f8",  # pragma: allowlist secret
        "secretValuePlaceholder",
        "Saisissez la valeur secrète",  # pragma: allowlist secret
    ),
    (
        "fr",
        "777e90edf4778b801ccba9a8f13fdf102bbc09a3",  # pragma: allowlist secret
        "passwordPlaceholder",
        "Saisissez le mot de passe",  # pragma: allowlist secret
    ),
    (
        "lv",
        "9d2a82c5f2e5890c1f5c5f548fd8f293d8301975",  # pragma: allowlist secret
        "passwordPlaceholder",
        "Ievadiet paroli",  # pragma: allowlist secret
    ),
    (
        "lv",
        "f89db902818624eeb200e7e701b32a685938c8b3",  # pragma: allowlist secret
        "secretValuePlaceholder",
        "Ievadiet slepeno vērtību",  # pragma: allowlist secret
    ),
    (
        "pl",
        "1069e38583a32def8ccfa4fb52643afc7463c189",  # pragma: allowlist secret
        "secretValuePlaceholder",
        "Wprowadź tajną wartość",  # pragma: allowlist secret
    ),
    (
        "pt",
        "a0a14183db152c18d37f5c1e9add403ef198ccd1",  # pragma: allowlist secret
        "passwordPlaceholder",
        "Digite a senha",  # pragma: allowlist secret
    ),
    (
        "pt",
        "ec3c29130beb66c2db3b8a2420bbd2930d6039ae",  # pragma: allowlist secret
        "secretValuePlaceholder",
        "Digite o valor secreto",  # pragma: allowlist secret
    ),
)

SECRETS_PLACEHOLDER_REASONS = {
    (f"autobot-frontend/src/i18n/locales/{locale}.json", "Secret Keyword", digest): (
        f"the i18n input placeholder `{label}` (security.secretsManager.{key}), not a credential; "
        f"the key `{key}` trips the Secret Keyword denylist. Plain SHA1 of the label reproduces this hash."
    )
    for locale, digest, key, label in _LABELS
}
