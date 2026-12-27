// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * What the upload forms say about an answer that isn't "added": the content was stored already (#24012),
 * or only some of its parts are stored (#24026).
 */
import type { useI18n } from 'vue-i18n'
import type { StoredParts } from '@/models/repositories/KnowledgeRepository'
import type { UploadFeedback } from '@/composables/knowledge/useKnowledgeUploadFeedback'

type Translate = ReturnType<typeof useI18n>['t']

/** What helps when only some parts are stored; a recording is transcribed from the start for that. */
export type StoreTheRest = 'addAgain' | 'uploadAgain' | 'transcribeAgain'

/** Null when the content is stored whole and this request added at least a part of it. */
export function storedNote(answer: StoredParts | undefined, t: Translate, remedy: StoreTheRest = 'addAgain'): string | null {
  if (answer?.status === 'duplicate') return t('knowledge.upload.alreadyStored')
  if (answer?.status !== 'partial') return null
  const { chunks_stored: stored = 0, chunks_total: total = 0, reused_parts: reused = 0 } = answer
  const key = reused === stored ? 'nothingNewStored' : 'storedInPart'
  return `${t(`knowledge.upload.${key}`, { stored, total })} ${t(`knowledge.upload.${remedy}`)}`
}

/** Tells the person what became of a text or a page; false when it has to stay in the form. */
export function reportStored(
  answer: StoredParts, feedback: UploadFeedback, t: Translate, added: string, after?: () => void,
): boolean {
  const note = storedNote(answer, t)
  if (note) {
    feedback.showNotice(note)
    return false
  }
  const reused = answer.reused_parts ?? 0
  feedback.showSuccess(reused ? t('knowledge.upload.partsAlreadyStored', { count: reused }, reused) : added, after)
  return true
}
