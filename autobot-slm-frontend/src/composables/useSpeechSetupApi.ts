// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Speech setup: the recognition choice (#24187), who speaks (#23066) and the optional speech models (#24022).
 *
 * Both live on AutoBot; the SLM backend forwards these calls and stores nothing. The forwarded
 * routes publish no schema on the SLM, so the shapes are written here; they are those of
 * `api/speech_setup.py` and `api/schemas_speech_models.py` on the AutoBot backend.
 */

import slmApiClient from '@/utils/ApiClient'

export interface SpeechProvider {
  id: string
  name: string
  configured: boolean
  languages: string[]
}

export interface SpeechOutputProvider {
  id: string
  /** The text to be spoken leaves AutoBot. */
  external: boolean
  languages: string[]
  /** False: what it needs is not on the server, so it cannot speak yet. */
  installed?: boolean
  /** False: an administrator has not set up what it needs. */
  configured?: boolean
}

/** The OpenAI-compatible speech server (#23314); both empty: none. */
export interface SpeechServer {
  base_url: string
  model_id: string
}

/** The OpenAI-compatible speech server that speaks (#23066); all empty: none. */
export interface SpeechOutputServer extends SpeechServer {
  voices: string[]
  default_voice: string
  languages: string[]
}

/** `choice`: null is not configured, `local` is AutoBot's own servers, else a provider id. */
export interface SpeechSetup {
  choice: string | null
  providers: SpeechProvider[]
  /** Absent from a backend without speech-output providers (#23066). */
  output_choice?: string | null
  output_providers?: SpeechOutputProvider[]
}

export interface SpeechModel {
  model_id: string
  language: string
  license: string
  size_bytes: number
  state: 'not_installed' | 'downloading' | 'stopped' | 'failed' | 'installed'
  done_bytes: number
  error: string
}

export interface SpeechModelList {
  supported: boolean
  cache_writable: boolean
  free_bytes: number
  models: SpeechModel[]
}

export function useSpeechSetupApi() {
  return {
    getSetup: async () => (await slmApiClient.get('/voice/speech-setup')) as SpeechSetup,
    saveChoice: async (choice: string | null) =>
      (await slmApiClient.put('/voice/speech-setup/choice', { choice })) as SpeechSetup,
    saveOutputChoice: async (choice: string | null) =>
      (await slmApiClient.put('/voice/speech-setup/output-choice', { choice })) as SpeechSetup,
    /** Refused (403) to anybody who may not change it. */
    getServer: async () => (await slmApiClient.get('/voice/speech-setup/server')) as SpeechServer,
    saveServer: async (server: SpeechServer) =>
      (await slmApiClient.put('/voice/speech-setup/server', server)) as SpeechSetup,
    /** Refused (403) to anybody who may not change it. */
    getOutputServer: async () => (await slmApiClient.get('/voice/speech-setup/output-server')) as SpeechOutputServer,
    saveOutputServer: async (server: SpeechOutputServer) =>
      (await slmApiClient.put('/voice/speech-setup/output-server', server)) as SpeechSetup,
    listModels: async () => (await slmApiClient.get('/voice/speech-models')) as SpeechModelList,
    downloadModel: async (modelId: string) => {
      await slmApiClient.post('/voice/speech-models/download', { model_id: modelId })
    },
    stopDownload: async (modelId: string) => {
      await slmApiClient.post('/voice/speech-models/stop', { model_id: modelId })
    },
    removeModel: async (modelId: string) => {
      await slmApiClient.post('/voice/speech-models/remove', { model_id: modelId })
    },
  }
}
