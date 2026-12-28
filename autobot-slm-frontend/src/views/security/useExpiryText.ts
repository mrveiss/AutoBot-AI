// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { useI18n } from 'vue-i18n'

/** How long a certificate still runs, in words: "Expired", "12d", or "Unknown" without a date. */
export function useExpiryText() {
  const { t } = useI18n()
  const expiryText = (days: number | null | undefined): string => {
    if (days == null) return t('securityView.unknownExpiry')
    return days <= 0 ? t('securityView.expired') : t('securityView.daysShort', { days })
  }
  return { expiryText }
}
