// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Speech recognition setup (#24187): the one choice.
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
}

export function useSpeechSetupApi() {
  return {
    getSetup: async () => (await slmApiClient.get('/voice/speech-setup')) as SpeechSetup,
    saveChoice: async (choice: string | null) =>
      (await slmApiClient.put('/voice/speech-setup/choice', { choice })) as SpeechSetup,
  }
}
