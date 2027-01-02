// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * useCommandPermissions
 *
 * Encapsulates all HTTP fetching for CommandPermissionDialog:
 *   - approveOrDeny:   POST /agent-terminal/sessions/{id}/approve  (allow/deny)
 *   - denyWithComment: POST /agent-terminal/sessions/{id}/approve  (deny, with a comment)
 *   - postComment:     POST /chat/direct  (feedback comment)
 *
 * Both mutations use apiClient.post wrapped in useLoadingState so the
 * dialog only wires one composable instead of managing two loading refs.
 *
 * Issue #6088: extract inline fetching from CommandPermissionDialog.
 */

import { ref, computed } from 'vue'
import type { Ref } from 'vue'
import apiClient from '@/utils/ApiClient'
import appConfig from '@/config/AppConfig.js'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { useLoadingState } from '@/composables/useLoadingState'
import { createLogger } from '@/utils/debugUtils'
import { getApiBase } from '@/config/ssot-config'
import { isAlreadyDecided, NO_PENDING_APPROVAL } from '@/utils/approvalResult'

const logger = createLogger('useCommandPermissions')

export interface ApproveResult {
  status: string
  error?: string
  [key: string]: unknown
}

export function useCommandPermissions() {
  const { isLoading: isApproving, wrap: wrapApprove } = useLoadingState()
  const { isLoading: isCommenting, wrap: wrapComment } = useLoadingState()

  const errorApprove = ref<Error | null>(null)
  const errorComment = ref<Error | null>(null)

  const isProcessing: Ref<boolean> = computed(() => isApproving.value || isCommenting.value)
  const error: Ref<Error | null> = computed(() => errorApprove.value ?? errorComment.value)

  /**
   * POST /agent-terminal/sessions/{terminalSessionId}/approve
   * Returns the raw response object so the caller can inspect status.
   */
  // The approver is the signed-in caller; the server records it (#17052).
  const approveOrDeny = async (
    terminalSessionId: string,
    approved: boolean
  ): Promise<ApproveResult> => {
    errorApprove.value = null
    return wrapApprove(async () => {
      try {
        const result = await apiClient.post<ApproveResult>(
          `${getApiBase()}/agent-terminal/sessions/${terminalSessionId}/approve`,
          { approved }
        )
        logger.debug('approveOrDeny response:', { approved, status: result.status })
        return result
      } catch (err) {
        // #19951: a 409 means already decided: the same stale answer the dialog already handles.
        if (isAlreadyDecided(err)) return { status: 'error', error: NO_PENDING_APPROVAL }
        throw err
      }
    })
  }

  /**
   * The same endpoint, denying with the person's comment. Returns the raw response:
   * the caller tells a 409, an error status and a 200 refusal apart.
   */
  const denyWithComment = async (terminalSessionId: string, comment: string): Promise<Response> => {
    const url = await appConfig.getApiUrl(
      `${getApiBase()}/agent-terminal/sessions/${terminalSessionId}/approve`
    )
    return fetchWithAuth(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        approved: false, // Deny the command; the server records the signed-in caller (#17052)
        comment // the person's alternative suggestion
      })
    })
  }

  /**
   * POST /chat/direct — submit user feedback comment.
   */
  const postComment = async (
    chatId: string | null | undefined,
    message: string
  ): Promise<unknown> => {
    errorComment.value = null
    return wrapComment(async () => {
      const response = await apiClient.post<unknown>(`${getApiBase()}/chat/direct`, {
        message,
        chat_id: chatId ?? null
      })
      logger.debug('postComment response received')
      return response
    })
  }

  return {
    isProcessing,
    isApproving,
    isCommenting,
    error,
    errorApprove,
    errorComment,
    approveOrDeny,
    denyWithComment,
    postComment
  }
}
