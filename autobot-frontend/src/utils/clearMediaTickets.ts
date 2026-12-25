// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** Drop the transcriber's playback cookies on sign-out (#23668); they are HttpOnly, so the server does it. */
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('clearMediaTickets')

export function clearMediaTickets(): void {
  Promise.resolve()
    .then(() =>
      apiClient.call('delete', '/api/transcriber/media-tickets', {
        credentials: 'include', // the cookies were set by a request that included them
        keepalive: true, // a sign-out redirects at once, which would cancel the request
        keepSessionOn401: true, // this runs during sign-out: a 401 must not start another one
      }),
    )
    .catch((error: unknown) => logger.warn('Could not drop the playback cookies', error))
}
