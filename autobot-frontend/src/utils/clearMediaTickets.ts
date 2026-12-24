// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** Drop the transcriber's playback cookies on sign-out (#23668); they are HttpOnly, so the server does it. */
import { getBackendUrl } from '@/config/ssot-config'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('clearMediaTickets')

export function clearMediaTickets(): void {
  Promise.resolve()
    .then(() => fetch(`${getBackendUrl()}/api/transcriber/media-tickets`, { method: 'DELETE', credentials: 'include' }))
    .catch((error: unknown) => logger.warn('Could not drop the playback cookies', error))
}
