// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Accept on a research source card (#12419, #18745): the page behind the card is stored through
 * `POST /knowledge_base/url`, which fetches it itself. The card's summary is not what is stored.
 * A card counts as accepted only once the server has said so; otherwise it stays open, with the reason.
 */
import { isHttpError } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import type { SourceCard } from '@/components/knowledge/knowledgeResearchTypes'
import { getApiBase } from '@/config/ssot-config'
import ApiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useAcceptResearchSource')

/** The route's limit on a title; a card without one is titled by its address, which may be longer. */
const TITLE_MAX_CHARS = 500
const GLOBAL_BOARD = '__global__'

type Translate = ReturnType<typeof useI18n>['t']

/** How the route says what became of the page. */
interface AcceptAnswer {
  status?: 'success' | 'duplicate' | 'partial'
  chunks_stored?: number
  chunks_total?: number
}

/** What the person reads for a refusal. The server's own text is English, so it is only logged. */
function refusalText(error: unknown, t: Translate): string {
  if (!isHttpError(error)) return t('knowledge.research.acceptFailed')
  const code = error.details?.detail_code
  const params = (error.details?.detail_params ?? {}) as Record<string, number>
  if (error.status === 403) return t('knowledge.research.acceptForbidden')
  if (code === 'upload.too_large') return t('knowledge.research.acceptTooLarge', { max: params.max_mb })
  if (code === 'upload.unsupported_type') return t('knowledge.research.acceptUnsupported')
  if (code === 'upload.ingest_incomplete') {
    return t('knowledge.research.acceptPartial', { stored: params.stored, total: params.total })
  }
  return t('knowledge.research.acceptFailed')
}

export function useAcceptResearchSource(boardId: () => string) {
  const { t } = useI18n()

  /** True when the source is in the knowledge base now; a second click while one runs does nothing. */
  async function acceptIntoKnowledge(card: SourceCard): Promise<boolean> {
    if (card.accepting || card.decision) return false
    card.accepting = true
    card.acceptError = null
    const board = boardId()
    try {
      const answer = await ApiClient.post<AcceptAnswer>(`${getApiBase()}/knowledge_base/url`, {
        url: card.url,
        title: card.title.slice(0, TITLE_MAX_CHARS),
        tags: ['web-research'],
        board_id: board === GLOBAL_BOARD ? undefined : board,
      })
      if (answer.status === 'partial') {
        const { chunks_stored: stored, chunks_total: total } = answer
        card.acceptError = t('knowledge.research.acceptPartial', { stored, total })
        return false
      }
      card.alreadyStored = answer.status === 'duplicate'
      card.decision = 'accepted'
      return true
    } catch (error) {
      logger.warn('Accepting a research source failed:', error)
      card.acceptError = refusalText(error, t)
      return false
    } finally {
      card.accepting = false
    }
  }

  return { acceptIntoKnowledge }
}
