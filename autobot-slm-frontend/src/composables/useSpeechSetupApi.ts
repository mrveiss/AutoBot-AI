// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Speech recognition setup (#24187): the one choice, and whether browsers may use their own recogniser (#24219).
 *
 * It lives on AutoBot; the SLM backend forwards these calls and stores nothing. The forwarded
 * routes publish no schema on the SLM, so the shapes are written here; they are those of
 * `api/speech_setup.py` on the AutoBot backend.
 */

import slmApiClient from '@/utils/ApiClient'

export interface SpeechProvider {
  id: string
  name: string
  configured: boolean
  languages: string[]
}

/** `choice`: null is not configured, `local` is AutoBot's own servers, else a provider id. */
export interface SpeechSetup {
  choice: string | null
  providers: SpeechProvider[]
  /** Absent from an older AutoBot: not allowed. */
  browser_recogniser_allowed?: boolean
}

export function useSpeechSetupApi() {
  return {
    getSetup: async () => (await slmApiClient.get('/voice/speech-setup')) as SpeechSetup,
    saveChoice: async (choice: string | null, browserAllowed: boolean) =>
      (await slmApiClient.put('/voice/speech-setup/choice', {
        choice,
        browser_recogniser_allowed: browserAllowed,
      })) as SpeechSetup,
  }
}
