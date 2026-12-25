// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { ref, toValue, type MaybeRefOrGetter } from 'vue'
import { getBackendUrl } from '@/config/ssot-config'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { createLogger } from '@/utils/debugUtils'
import { httpErrorFrom, isHttpError } from '@autobot/ui'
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
  /** Why the last request failed; `reason` is the server's own words when it sent some. */
  const failure = ref<{ reason: string | null } | null>(null)
  let controller: AbortController | null = null

  /** Show a stored result of *action* without generating it again. */
  function show(action: AiAnalysisAction) {
    activeAction.value = action
    content.value = ''
    progress.value = null
    missing.value = []
    failure.value = null
  }

  function abort() {
    controller?.abort()
  }

  async function ask(options: AskOptions) {
    const { action, customQuestion, language } = options
    progress.value = null
    missing.value = []
    activeAction.value = action
    streaming.value = true
    content.value = ''
    failure.value = null
    controller = new AbortController()

    const url = `${getBackendUrl()}/api/transcriber/recordings/${toValue(recordingId)}/ai/ask`

    try {
      const resp = await fetchWithAuth(url, {
        method: 'POST',
        signal: controller.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          action,
          custom_question: action === 'custom' ? customQuestion : null,
          ...(language ? { language } : {})
        }),
      })

      if (!resp.ok) throw await httpErrorFrom(resp)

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
            failure.value = { reason: String(parsed.error) }
            return false
          }
        } catch {
          // Ignore malformed JSON in SSE stream
        }
      })
    } catch (err) {
      if ((err as { name?: string } | null)?.name === 'AbortError') return
      logger.error('AI ask failed', err)
      failure.value = { reason: isHttpError(err) ? err.detail : null }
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
    failure,
    ask,
    show,
    abort,
  }
}
