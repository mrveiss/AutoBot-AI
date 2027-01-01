// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Command Approval Composable
 *
 * Handles command approval logic for the chat interface including:
 * - Approve/deny commands
 * - Poll command execution state
 * - Comment functionality
 * - Auto-approve settings
 * - Remember approval for project (Permission v2)
 *
 * Issue #184: Extracted from ChatMessages.vue for better maintainability
 * Issue: Permission System v2 - Claude Code Style
 */

import { ref } from 'vue'
import { isAlreadyDecided, NO_PENDING_APPROVAL } from '@/utils/approvalResult'
import appConfig from '@/config/AppConfig.js'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import apiClient from '@/utils/ApiClient'
import { useNotificationBus } from '@/composables/useNotificationBus'
import { createLogger } from '@/utils/debugUtils'
import { useChatStore } from '@/stores/useChatStore'
import { usePermissionStore } from '@/stores/usePermissionStore'
import { getApiBase } from '@/config/ssot-config'
import { getRiskSeverity, type RiskSeverity } from '@/utils/riskLevel'
import i18n from '@/i18n'
import { ownValue } from '@autobot/ui'

const logger = createLogger('useCommandApproval')

export interface CommandApprovalState {
  processingApproval: boolean
  showCommentInput: boolean
  activeCommentSessionId: string | null
  approvalComment: string
  pendingApprovalDecision: boolean | null
  autoApproveFuture: boolean
  rememberForProject: boolean // Permission v2: Remember approval for this project
  currentProjectPath: string | null // Permission v2: Current project path
}

export interface CommandResult {
  state: 'completed' | 'failed' | 'denied' | 'timeout' | 'error'
  output?: string
  stderr?: string
  return_code?: number
  command?: string
  error?: string
}

export interface ApprovalResponse {
  /** `completed_with_errors` (#15073): the command ran, a step after it failed. */
  status: 'approved' | 'denied' | 'error' | 'completed_with_errors' | string
  comment?: string
  /** Developer-facing detail. English, untranslated — for the log, not the toast. */
  error?: string
  /** Stable identifier for the outcome; the only thing safe to translate on. */
  error_code?: string
  /** Set with `completed_with_errors`: which post-execution step raised. */
  post_execution_error?: string
  result?: Record<string, unknown>
}

/**
 * Backend `error_code` -> translation key (#15073).
 *
 * Explicit, not interpolated: an unknown code must fall back to the prose the
 * backend sent, never render a raw `ui.commandPermission.<code>` path at a
 * user.
 */
const APPROVAL_ERROR_CODE_KEYS: Record<string, string> = {
  executionFailed: 'ui.commandPermission.executionFailed',
  postExecutionFailed: 'ui.commandPermission.postExecutionFailed'
}

/** Translate a backend outcome, falling back to its untranslated detail. */
export function translateApprovalOutcome(code?: string, detail?: string): string {
  const key = ownValue(APPROVAL_ERROR_CODE_KEYS, code, null)
  if (key) return i18n.global.t(key)
  return detail || i18n.global.t('ui.commandPermission.executionFailed')
}

export function useCommandApproval() {
  const { showToast } = useNotificationBus()
  const chatStore = useChatStore()
  const permissionStore = usePermissionStore()

  // State
  const processingApproval = ref(false)
  const showCommentInput = ref(false)
  const activeCommentSessionId = ref<string | null>(null)
  const approvalComment = ref('')
  const pendingApprovalDecision = ref<boolean | null>(null)
  const autoApproveFuture = ref(false)

  // Permission v2: Remember for project state
  const rememberForProject = ref(false)
  const currentProjectPath = ref<string | null>(null)
  const currentUserId = ref<string>('web_user')

  // Issue #820: Track active polling for cancellation
  let pollingAbortController: AbortController | null = null
  let pollingTimerId: ReturnType<typeof setTimeout> | null = null

  // Helper notification
  const notify = (message: string, type: 'info' | 'success' | 'warning' | 'error' = 'info') => {
    showToast(message, type, type === 'error' ? 5000 : 3000)
  }

  /**
   * Set the current project path for approval memory
   * Permission v2: Called when project context changes
   */
  const setProjectContext = (projectPath: string | null, userId?: string) => {
    currentProjectPath.value = projectPath
    if (userId) {
      currentUserId.value = userId
    }
    logger.debug('Project context set:', { projectPath, userId })
  }

  /**
   * Cancel any active polling loop (#820).
   */
  const cancelPolling = () => {
    if (pollingAbortController) {
      pollingAbortController.abort()
      pollingAbortController = null
    }
    if (pollingTimerId) {
      clearTimeout(pollingTimerId)
      pollingTimerId = null
    }
  }

  /**
   * Poll command state from queue with cancellation support (#820).
   */
  const pollCommandState = async (
    command_id: string,
    callback: (result: CommandResult) => void
  ) => {
    // Cancel any previous polling before starting new one
    cancelPolling()

    const maxAttempts = 100 // 100 * 500ms = 50 seconds max
    let attempt = 0
    pollingAbortController = new AbortController()
    const signal = pollingAbortController.signal

    const poll = async () => {
      if (signal.aborted) return // Stop if cancelled

      try {
        const backendUrl = await appConfig.getApiUrl(
          `${getApiBase()}/agent-terminal/commands/${command_id}`
        )
        const response = await fetchWithAuth(backendUrl, { signal }) // fetchWithAuth retained: AbortController signal for polling abort — exempt (#6256)

        if (!response.ok) {
          logger.error('Failed to get command state:', response.status)
          if (attempt < maxAttempts && !signal.aborted) {
            attempt++
            pollingTimerId = setTimeout(poll, 500)
          } else if (!signal.aborted) {
            callback({ state: 'error', error: 'HTTP error' })
          }
          return
        }

        const command = await response.json()
        logger.debug(`Command state (attempt ${attempt + 1}):`, command.state)

        // Check if command is finished
        if (
          command.state === 'completed' ||
          command.state === 'failed' ||
          command.state === 'denied'
        ) {
          logger.debug('Command finished:', {
            state: command.state,
            output_length: command.output?.length || 0,
            return_code: command.return_code
          })
          callback({
            state: command.state,
            output: command.output,
            stderr: command.stderr,
            return_code: command.return_code,
            command: command.command
          })
          return // Stop polling
        }

        // Command still running - poll again
        if (attempt < maxAttempts && !signal.aborted) {
          attempt++
          pollingTimerId = setTimeout(poll, 500) // Poll every 500ms
        } else if (!signal.aborted) {
          logger.error('Polling timed out after 50 seconds')
          callback({ state: 'timeout', error: 'Polling timeout' })
        }
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') return
        logger.error('Polling error:', error)
        if (attempt < maxAttempts && !signal.aborted) {
          attempt++
          pollingTimerId = setTimeout(poll, 500)
        } else if (!signal.aborted) {
          callback({ state: 'error', error: (error as Error).message })
        }
      }
    }

    // Start polling
    logger.debug('Starting command state polling for:', command_id)
    poll()
  }

  /**
   * Approve or deny a command via HTTP POST to agent-terminal API
   *
   * Permission v2: If rememberForProject is true and user approves,
   * stores the approval in project memory for future auto-approval.
   */
  const approveCommand = async (
    terminal_session_id: string,
    approved: boolean,
    comment?: string,
    command_id?: string,
    onMessageUpdate?: (sessionId: string, status: string, comment?: string) => void,
    commandInfo?: { command: string; risk_level: string } // Permission v2: Command details for memory
  ) => {
    if (!terminal_session_id) {
      logger.error('No terminal_session_id provided for approval')
      return
    }

    processingApproval.value = true
    const approvalChatId = chatStore.currentSessionId ?? undefined // #21357: the card's chat, fixed before any await
    logger.debug(
      `${approved ? 'Approving' : 'Denying'} command for session:`,
      terminal_session_id
    )
    if (comment) {
      logger.debug('With comment:', comment)
    }
    if (autoApproveFuture.value) {
      logger.debug('Auto-approve similar commands in future:', autoApproveFuture.value)
    }
    if (rememberForProject.value) {
      logger.debug('Remember for project:', currentProjectPath.value)
    }

    try {
      const result = await apiClient.post<ApprovalResponse>(
        `${getApiBase()}/agent-terminal/sessions/${terminal_session_id}/approve`,
        {
          approved, // the approver is the signed-in caller, recorded server-side (#17052)
          comment: comment || null,
          auto_approve_future: autoApproveFuture.value, // Send auto-approve preference
          remember_for_project: rememberForProject.value, // Permission v2
          project_path: currentProjectPath.value, // Permission v2
        }
      )
      logger.debug('Approval response:', result)

      if (result.status === 'approved' || result.status === 'denied') {
        logger.debug(`Command ${approved ? 'approved' : 'denied'} successfully`)
        notify(`Command ${approved ? 'approved' : 'denied'}`, approved ? 'success' : 'warning')

        // Callback to update message metadata
        if (onMessageUpdate) {
          onMessageUpdate(terminal_session_id, result.status, comment || result.comment)
        }

        // START POLLING: If approved and we have command_id, poll for completion
        if (result.status === 'approved' && approved && command_id) {
          logger.debug('Starting polling for approved command:', command_id)

          pollCommandState(command_id, pollResult => {
            logger.debug('Command execution complete:', pollResult)

            if (pollResult.state === 'completed') {
              logger.debug('Command completed successfully')
              logger.debug('Output:', pollResult.output)
              // Note: Backend already handles LLM interpretation and sends it to chat
              // The output will appear naturally through the WebSocket/streaming flow
            } else if (pollResult.state === 'failed') {
              logger.error('Command failed:', pollResult.stderr)
              notify(i18n.global.t('ui.commandPermission.executionFailed'), 'error')
            } else if (pollResult.state === 'timeout') {
              logger.warn('Polling timed out')
              notify('Command execution timed out', 'warning')
            } else if (pollResult.state === 'error') {
              logger.error('Polling error:', pollResult.error)
              notify('Command polling error', 'error')
            }
          })
        } else if (!command_id && approved) {
          logger.warn('No command_id available for polling (legacy approval flow)')
        }

        // Permission v2: Store approval in project memory if requested
        if (
          rememberForProject.value &&
          approved &&
          currentProjectPath.value &&
          commandInfo &&
          permissionStore.isEnabled
        ) {
          const stored = await permissionStore.storeApproval(
            currentProjectPath.value,
            currentUserId.value,
            commandInfo.command,
            commandInfo.risk_level,
            'Bash',
            comment
          )
          if (stored) {
            logger.info('Approval stored in project memory')
            notify('Approval remembered for this project', 'info')
          }
        }

        // Reset checkboxes after submission
        autoApproveFuture.value = false
        rememberForProject.value = false
        // Issue #680: Clear pending approval flag to allow polling to resume
        chatStore.setPendingApproval(false, approvalChatId)
      } else if (result.status === 'completed_with_errors') {
        // #15073: the command RAN. Its output is real and already in `result`;
        // only the bookkeeping after it is incomplete, so there is nothing to
        // poll for and this is a warning, not an execution failure.
        logger.error('Post-execution failure:', result.post_execution_error)
        notify(translateApprovalOutcome(result.error_code, result.error), 'warning')
        if (onMessageUpdate) {
          onMessageUpdate(terminal_session_id, 'approved', comment || result.comment)
        }
        chatStore.setPendingApproval(false, approvalChatId)
      } else if (result.status === 'error') {
        logger.error('Approval error:', result.error)
        notify(translateApprovalOutcome(result.error_code, result.error), 'error')
        // Issue #680: Clear pending approval flag on error too
        chatStore.setPendingApproval(false, approvalChatId)
      }

      processingApproval.value = false
    } catch (error) {
      if (isAlreadyDecided(error)) {
        // #19951: already decided - nothing ran again; this card is stale, not failed.
        logger.warn('Approval already decided:', terminal_session_id)
        processingApproval.value = false
        chatStore.setPendingApproval(false, approvalChatId)
        return
      }
      logger.error('Error sending approval:', error)
      notify('Failed to process command approval', 'error')
      processingApproval.value = false
      // Issue #680: Clear pending approval flag on exception
      chatStore.setPendingApproval(false, approvalChatId)
    }
  }

  /**
   * Prompt user for a comment before approving/denying
   */
  const promptForComment = (sessionId: string) => {
    showCommentInput.value = true
    activeCommentSessionId.value = sessionId
    approvalComment.value = ''
    pendingApprovalDecision.value = null
  }

  /**
   * Submit approval with a comment
   */
  const submitApprovalWithComment = async (
    sessionId: string,
    approved: boolean | null,
    command_id?: string,
    onMessageUpdate?: (sessionId: string, status: string, comment?: string) => void
  ) => {
    if (!approvalComment.value.trim()) {
      logger.warn('Cannot submit approval with empty comment')
      return
    }

    // Determine approval decision
    const finalDecision = approved !== null ? approved : pendingApprovalDecision.value

    if (finalDecision === null) {
      logger.error('No approval decision provided')
      return
    }

    // Call existing approveCommand with comment
    await approveCommand(
      sessionId,
      finalDecision,
      approvalComment.value,
      command_id,
      onMessageUpdate
    )

    // Reset state
    cancelComment()
  }

  /**
   * Cancel comment input
   */
  const cancelComment = () => {
    showCommentInput.value = false
    activeCommentSessionId.value = null
    approvalComment.value = ''
    pendingApprovalDecision.value = null
  }

  /**
   * Get risk level CSS class
   */
  const getRiskClass = (riskLevel: string): string => {
    const riskClasses: Record<RiskSeverity, string> = {
      low: 'text-green-600',
      medium: 'text-yellow-600',
      high: 'text-orange-600',
      critical: 'text-autobot-error'
    }
    const severity = getRiskSeverity(riskLevel)
    return severity ? riskClasses[severity] : 'text-gray-600'
  }

  /**
   * Simple approve/deny for CommandPermissionDialog (#6088).
   * Posts to agent-terminal approve endpoint and returns the raw response data.
   */
  const approveCommandForDialog = async (
    terminalSessionId: string,
    approved: boolean
  ): Promise<ApprovalResponse> => {
    try {
      return await apiClient.post<ApprovalResponse>(
        `${getApiBase()}/agent-terminal/sessions/${terminalSessionId}/approve`,
        { approved }
      )
    } catch (err) {
      if (isAlreadyDecided(err)) return { status: 'error', error: NO_PENDING_APPROVAL } as ApprovalResponse // #19951
      throw err
    }
  }

  /**
   * Submit a chat comment via /chat/direct (#6088).
   */
  const submitChatComment = async (
    chatId: string | null | undefined,
    message: string
  ): Promise<unknown> => {
    const response = await apiClient.post<{ data?: unknown }>(`${getApiBase()}/chat/direct`, {
      message,
      chat_id: chatId
    })
    return response
  }

  return {
    // State
    processingApproval,
    showCommentInput,
    activeCommentSessionId,
    approvalComment,
    pendingApprovalDecision,
    autoApproveFuture,

    // Permission v2: Project memory state
    rememberForProject,
    currentProjectPath,

    // Methods
    approveCommand,
    pollCommandState,
    cancelPolling,
    promptForComment,
    submitApprovalWithComment,
    cancelComment,
    getRiskClass,

    // Permission v2: Project context methods
    setProjectContext,

    // CommandPermissionDialog helpers (#6088)
    approveCommandForDialog,
    submitChatComment
  }
}
