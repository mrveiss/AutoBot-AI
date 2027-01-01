// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** What the person is told when a message could not be sent, split out of ChatController (size ceiling). */

import i18n from '@/i18n'
import { extractErrorMessage, isRequestTimeout } from '@/utils/errorExtract'

export function sendErrorText(error: unknown): string {
  const status = (error as { status?: number }).status
  const message = extractErrorMessage(error, i18n.global.t('common.unknownError'))

  if (status === 422) {
    return i18n.global.t('chat.errors.invalidFormat')
  }
  if (status === 404) {
    return i18n.global.t('chat.errors.serviceUnavailable')
  }
  if (status === 500) {
    return i18n.global.t('chat.errors.serverError')
  }
  if ((error as { name?: string }).name === 'NetworkError') {
    return i18n.global.t('chat.errors.networkFailed')
  }
  // By type only: the send path is native fetch / the kit client, no producer of ours words a timeout as text (#21581)
  if (isRequestTimeout(error) || isRequestTimeout((error as { cause?: unknown } | null)?.cause)) {
    return i18n.global.t('chat.errors.timeout')
  }

  return i18n.global.t('chat.errors.sendFailed', { error: message })
}
