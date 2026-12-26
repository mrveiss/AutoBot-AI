// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import apiClient from '@/utils/ApiClient'
import type { components } from '@/types/generated/api'

type Schemas = components['schemas']
type PageReply = Promise<Schemas['PlaywrightBrowserActionResponse']>

export type BrowserNavStep = 'back' | 'forward' | 'reload'

/**
 * The browser-worker calls of one chat browser, scoped to its session (#11539, #22142).
 *
 * The generated request types mark fields the backend defaults (`wait_until`, `timeout`,
 * `deltaX`, `deltaY`) as required. The casts keep them off the wire, so the defaults stay
 * the backend's.
 */
export function useBrowserWorkerApi(sessionId: () => string | null | undefined) {
  const session = () => ({ session_id: sessionId() || undefined })

  const steps: Record<BrowserNavStep, () => PageReply> = {
    back: () => apiClient.call('post', '/api/playwright/back', { body: session() }),
    forward: () => apiClient.call('post', '/api/playwright/forward', { body: session() }),
    reload: () =>
      apiClient.call('post', '/api/playwright/reload', {
        body: session() as Schemas['PlaywrightReloadRequest']
      })
  }

  return {
    status: () => apiClient.call('get', '/api/playwright/worker-status', { query: session() }),
    navigate: (url: string) =>
      apiClient.call('post', '/api/playwright/navigate', {
        body: { url, ...session() } as Schemas['PlaywrightNavigateRequest']
      }),
    screenshot: () => apiClient.call('post', '/api/playwright/worker-screenshot', { body: session() }),
    step: (name: BrowserNavStep) => steps[name](),
    interact: (action: string, params: Record<string, unknown>) =>
      apiClient.call('post', '/api/playwright/interact', {
        body: { action, ...params, ...session() } as Schemas['PlaywrightInteractRequest']
      })
  }
}
