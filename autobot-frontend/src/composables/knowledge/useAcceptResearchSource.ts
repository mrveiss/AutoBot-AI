// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Accept on a research source card (#12419, #18745): the page behind the card is stored through
 * `POST /knowledge_base/url`, which fetches it itself. The card's summary is not what is stored.
 * A card counts as accepted only once the server has said so; otherwise it stays open, with the reason.
 * When no answer came, it says that the server may still have stored the page.
 */
import { isHttpError } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import type { SourceCard } from '@/components/knowledge/knowledgeResearchTypes'
import appConfig from '@/config/AppConfig.js'
import { getApiBase } from '@/config/ssot-config'
import type { StoredParts } from '@/models/repositories/KnowledgeRepository'
import ApiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { isRequestTimeout } from '@/utils/errorExtract'

const logger = createLogger('useAcceptResearchSource')

/** The route's limit on a title. */
const TITLE_MAX_CHARS = 500
const GLOBAL_BOARD = '__global__'
/** A proxy gave up on the answer; the server may still be storing the page. */
const UNANSWERED_STATUSES = [502, 504]

type Translate = ReturnType<typeof useI18n>['t']

/** What the person reads for a refusal. The server's own text is English, so it is only logged. */
function refusalText(error: unknown, t: Translate): string {
  if (isRequestTimeout(error) || (isHttpError(error) && UNANSWERED_STATUSES.includes(error.status))) {
    return t('knowledge.research.acceptUnconfirmed')
  }
  if (!isHttpError(error)) return t('knowledge.research.acceptFailed')
  const code = error.details?.detail_code
  const params = (error.details?.detail_params ?? {}) as Record<string, number>
  if (error.status === 403) return t('knowledge.research.acceptForbidden')
  if (code === 'upload.too_large') return t('knowledge.research.acceptTooLarge', { max: params.max_mb })
  if (code === 'upload.unsupported_type') return t('knowledge.research.acceptUnsupported')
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
      const answer = await ApiClient.post<StoredParts>(
        `${getApiBase()}/knowledge_base/url`,
        {
          url: card.url,
          // A card without a title shows its address; send none, so the page's own is used.
          title: card.title === card.url ? undefined : card.title.slice(0, TITLE_MAX_CHARS),
          tags: ['web-research'],
          board_id: board === GLOBAL_BOARD ? undefined : board,
        },
        // The server fetches the page and stores it in rounds: more than the default limit allows.
        { timeout: appConfig.getTimeout('knowledge') },
      )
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
