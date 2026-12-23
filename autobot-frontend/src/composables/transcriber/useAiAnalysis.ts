// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { ref, toValue, type MaybeRefOrGetter } from 'vue'
import { getBackendUrl } from '@/config/ssot-config'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { createLogger } from '@/utils/debugUtils'
import { readSseLines, sseData } from '@/utils/sseReader'

const logger = createLogger('useAiAnalysis')

export type AiAnalysisAction = 'summarize' | 'key_facts' | 'protocol' | 'custom'

export interface AskOptions {
  action: AiAnalysisAction
  customQuestion?: string
  /** ISO 639 code; the meeting's main language when omitted. */
  language?: string
}

/**
 * Composable for AI analysis SSE streaming
 * Handles fetch-based SSE stream parsing for transcriber AI analysis.
 *
 * Uses the `fetchWithAuth` bridge (not the retrying `apiClient.get`/`.post`
 * convenience methods) so the JWT is attached consistently while the raw
 * `Response.body` reader stays available for incremental SSE parsing and the
 * long-lived stream is not aborted by a request timeout.
 */
export function useAiAnalysis(recordingId: MaybeRefOrGetter<number>) {
  const streaming = ref(false)
  const content = ref('')
  const activeAction = ref<AiAnalysisAction | ''>('')
  const progress = ref<{ done: number; total: number } | null>(null)
  const missing = ref<[number, number][]>([])

  async function ask(options: AskOptions) {
    const { action, customQuestion, language } = options
    progress.value = null
    missing.value = []
    activeAction.value = action
    streaming.value = true
    content.value = ''

    const url = `${getBackendUrl()}/api/transcriber/recordings/${toValue(recordingId)}/ai/ask`

    try {
      const resp = await fetchWithAuth(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          action,
          custom_question: action === 'custom' ? customQuestion : null,
          ...(language ? { language } : {})
        }),
      })

      const reader = resp.body?.getReader()

      if (!reader) {
        throw new Error('No response body reader available')
      }

      await readSseLines(reader, (line) => {
        const data = sseData(line)?.trim()
        if (data === undefined) return
        if (data === '[DONE]') return false
        try {
          const parsed = JSON.parse(data)
          if (parsed.progress) progress.value = parsed.progress
          if (parsed.missing) missing.value = parsed.missing
          if (parsed.content) {
            content.value += parsed.content
          }
          if (parsed.error) {
            content.value = `Error: ${parsed.error}`
            return false
          }
        } catch {
          // Ignore malformed JSON in SSE stream
        }
      })
    } catch (err) {
      logger.error('AI ask failed', err)
      content.value = 'Analysis failed. Please try again.'
    } finally {
      streaming.value = false
    }
  }

  return {
    streaming,
    content,
    activeAction,
    progress,
    missing,
    ask,
  }
}
