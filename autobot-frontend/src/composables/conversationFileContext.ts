// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * What the parts of `useConversationFiles` share (#21226): the types, the state that more than one part writes, and
 * the text of a failure.
 */

import { ref, toValue, type MaybeRefOrGetter, type Ref } from 'vue'
import i18n from '@/i18n'
import { useApiClient, type ApiClientType } from '@/plugins/api'
import { extractApiErrorMessage } from '@/utils/errorExtract'
import { describeApiRefusal } from '@/utils/conversationFileUpload'
import { useLoadingState } from './useLoadingState'

/**
 * File metadata interface matching backend ConversationFile model
 */
export interface ConversationFile {
  file_id: string
  filename: string
  file_type: 'upload' | 'generated' | 'created'
  mime_type: string
  size_bytes: number
  upload_timestamp: string
  download_url: string
}

/**
 * File statistics for conversation
 */
export interface FileStats {
  total_files: number
  total_size_bytes: number
  uploads_count: number
  generated_count: number
}

export interface ConversationFileContext {
  api: ApiClientType
  /** Resolved per call so a conversation switch is honoured by every request. */
  currentSessionId: () => string
  /** The address of the current conversation's files. */
  conversationApi: () => string
  files: Ref<ConversationFile[]>
  error: Ref<string | null>
  /**
   * Mutations (upload, delete, ...) in flight for the CURRENT conversation (#21159). `resetOps()` on a conversation
   * switch drops those started in the previous one so they neither count toward `loading` nor settle the new count.
   */
  opLoading: Ref<boolean>
  wrap: <T>(fn: () => Promise<T>) => Promise<T>
  resetOps: () => void
}

/** `addressOf` builds the address of a conversation's files from the way to read its session ID. */
export function createConversationFileContext(
  sessionIdSource: MaybeRefOrGetter<string>, addressOf: (currentSessionId: () => string) => () => string,
): ConversationFileContext {
  const currentSessionId = (): string => toValue(sessionIdSource)
  const { isLoading: opLoading, wrap, reset: resetOps } = useLoadingState()
  return {
    api: useApiClient(),
    currentSessionId,
    conversationApi: addressOf(currentSessionId),
    files: ref<ConversationFile[]>([]),
    error: ref<string | null>(null),
    opLoading,
    wrap,
    resetOps,
  }
}

/** The translated text for a `chat.conversationFiles.*` key (#21159). */
export function tr(key: string): string {
  return i18n.global.t(`chat.conversationFiles.${key}`)
}

/**
 * A failure's user-facing text, from the already-translated fallback: a recognised 413 refusal translated (#20723),
 * else the server's own detail when it sent one, else the fallback (#21159).
 */
export function failureText(err: unknown, fallback: string): string {
  const t = (key: string, params?: Record<string, unknown>) => i18n.global.t(key, params ?? {})
  // An empty message (e.g. `new Error('')`) is no message: the translated fallback applies (#21185).
  return describeApiRefusal(err, t) ?? (extractApiErrorMessage(err, fallback) || fallback)
}

/** False, with the reason shown, when there is no conversation or no file to act on. */
export function hasTarget(ctx: ConversationFileContext, fileId: string): boolean {
  if (ctx.currentSessionId() && fileId) return true
  ctx.error.value = tr('missingParameters')
  return false
}
