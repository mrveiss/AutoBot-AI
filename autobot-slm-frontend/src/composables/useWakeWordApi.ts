// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Wake word settings (#20976): one set for the installation.
 *
 * They live on AutoBot; the SLM backend forwards these calls and stores nothing. The forwarded routes
 * publish no schema on the SLM, so the shapes are written here; they are those of `api/wake_word.py`
 * on the AutoBot backend. Every change answers with what is now saved.
 */

import slmApiClient from '@/utils/ApiClient'

export interface WakeWordSettings {
  enabled: boolean
  confidence_threshold: number
  cooldown_seconds: number
}

export interface WakeWordList {
  wake_words: string[]
}

/** `success` false on an add: the word is already configured. */
export interface WakeWordChange extends WakeWordList {
  success: boolean
}

export function useWakeWordApi() {
  return {
    getWords: async () => (await slmApiClient.get('/wake_word/words')) as WakeWordList,
    getConfig: async () => (await slmApiClient.get('/wake_word/config')) as WakeWordSettings,
    addWord: async (word: string) =>
      (await slmApiClient.post('/wake_word/words', { wake_word: word })) as WakeWordChange,
    removeWord: async (word: string) =>
      (await slmApiClient.delete(`/wake_word/words/${encodeURIComponent(word)}`)) as WakeWordChange,
    saveConfig: async (changes: Pick<WakeWordSettings, 'confidence_threshold' | 'cooldown_seconds'>) =>
      ((await slmApiClient.put('/wake_word/config', changes)) as { config: WakeWordSettings }).config,
    setEnabled: async (enabled: boolean) => {
      const answer = enabled
        ? await slmApiClient.post('/wake_word/enable')
        : await slmApiClient.post('/wake_word/disable')
      return (answer as { config: WakeWordSettings }).config
    },
  }
}
