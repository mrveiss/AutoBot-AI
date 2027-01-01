// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { useChatStore, type ChatSession } from '@/stores/useChatStore'
import { useAppStore } from '@/stores/useAppStore'
import { chatRepository } from '@/models/repositories'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { extractErrorMessage, streamErrorText, translatedFrame } from '@/utils/errorExtract'
import i18n from '@/i18n'
import type { ChatMessage } from '@/types/api'
import { requestQueue } from '@/composables/useRequestQueue'
import { stripBracketTags } from '@/utils/llmProtocolTags'
import { showStreamNotice } from '@/utils/attachmentNotice'
import { keepContextSummary, withoutContextSummary } from '@/utils/contextSummary'
import { turnMetadata } from '@/utils/turnLanguage'
import { keepUnansweredQuestions } from './stallQuestions'
import { clearForReload, importLoadedSessions } from './loadedSessions'
import { adoptCreatedSession, companyMetadata } from './createdSession'
import { currentSurfaceKey } from '@/stores/chatSurfaceSession'
import { ActiveStreams, type SentMessage } from './activeStreams'
import { sendErrorText } from './sendErrorText'
import { confirmDeletionPersisted } from './deletionCheck'
import { StreamThrottle } from './streamThrottle'
import { turnSent } from '@/composables/voiceTiming'
import { mapMessageType, streamMetadata } from './streamFormat'
import { DeltaAssembler } from './deltaFrames'
import { readSseLines } from '@/utils/sseReader'
import { chatFilesKept } from '@/utils/chatFilesKept'
import { closeOnCompanyRefusal, CompanyRefusalHandled } from './companyRefusal'

const logger = createLogger('ChatController')

/** Shape of a buffered (non-streaming) JSON response from the chat backend */
interface ChatJsonResponseData {
  response?: string
  content?: string
  // #11843: stable backend message id — reused so a later poll / live-event
  // echo of the same reply dedups instead of rendering a second bubble.
  message_id?: string
  id?: string
  model?: string
  tokens_used?: number
  response_time?: number
  processing_time?: number
  message_type?: string
  knowledge_status?: string
  sources?: unknown
  librarian_engaged?: boolean
  mcp_used?: boolean
  workflow_messages?: Array<{
    text?: string
    content?: string
    sender?: string
    type?: string
    metadata?: Record<string, unknown>
  }>
}

/** Shape of a message-send request passed internally */
interface SendMessageRequest {
  message: string
  chatId: string
  options: Record<string, unknown>
}

/** #21357: per-stream state; `sessionId` is the chat the stream was started in, fixed for its whole life. */
interface StreamState {
  reportedError: boolean
  sessionId?: string
  frames: DeltaAssembler // #23258: rebuilds each reply from its delta / final / cumulative frames
}

export class ChatController {
  // FIXED: Lazy initialization - stores only created when accessed, not at module load
  private _chatStore?: ReturnType<typeof useChatStore>
  private _appStore?: ReturnType<typeof useAppStore>
  private retryAttempts = 3
  private _listSeq = 0 // #21997: the newest loadChatSessions owns the list
  private retryDelay = 1000

  private _activeStreams = new ActiveStreams() // #21357
  private _throttle = new StreamThrottle({ // Issue #1312
    updateMessage: (id, updates, sid) => this.chatStore.updateMessage(id, updates, sid),
    setPreview: preview => this.chatStore.setStreamingPreview(preview),
    isOpenChat: sid => this.isOpenChat(sid)
  })

  constructor() {
    // Stores will be initialized lazily when needed
  }

  // Lazy initialization of chatStore
  private get chatStore() {
    if (!this._chatStore) {
      this._chatStore = useChatStore()
    }
    return this._chatStore
  }

  // Lazy initialization of appStore
  private getAppStore(): ReturnType<typeof useAppStore> | null {
    if (!this._appStore) {
      try {
        this._appStore = useAppStore()
      } catch {
        logger.warn('AppStore not available, running without store integration')
        return null
      }
    }
    return this._appStore
  }

  // Enhanced message operations with comprehensive error handling
  async sendMessage(content: string, options?: Record<string, unknown>, onSent?: (chatId: string, sent: SentMessage) => void): Promise<string> {
    let originSessionId: string | undefined // #21357: the chat this send started in
    let registered = false
    let sent: SentMessage | undefined // #16805
    try {
      // #6693: don't toggle the global appStore.isLoading flag here. App.vue wraps the
      // entire <router-view> in a UnifiedLoadingView bound to it, so flipping it on a send
      // blanks the chat history during the request. chatStore.setTyping is the per-message UX.
      this.chatStore.setTyping(true)

      // #11690: merge any active request-context (e.g. { company_id } for the
      // CEO-chat route) so scoped views get their tools without ChatInterface
      // needing props. Explicit call-site options win. Empty by default → the
      // general /chat send is unchanged.
      const activeCtx = this.chatStore.activeChatContext
      if (activeCtx && Object.keys(activeCtx).length > 0) {
        options = { ...activeCtx, ...options }
      }

      // Validate message content
      const validation = this.validateMessage(content)
      if (!validation.valid) {
        throw new Error(validation.error)
      }

      // #6746: ensure session exists BEFORE addMessage. addMessage no longer
      // creates a session as a side effect (that was a major churn source —
      // see #6745). Order: session-first, then attach message.
      // #21357: keep the id creation returned. #23167: a restored id the list lacks (a company chat) gets a new chat
      originSessionId = this.chatStore.currentSession?.id ?? (await this._activeStreams.making(() => this.createNewSession()))
      sent = this._activeStreams.beginMessage(originSessionId) // before the POST: a switch away and back keeps the indicator (#21357)
      registered = true
      onSent?.(originSessionId, sent) // #22987: voice reads the reply from here on
      turnSent() // #21365: one timing record per turn
      if (this.isOpenChat(originSessionId)) this.chatStore.setTyping(true) // #24051: making its chat ended it
      const userMessageId = this.chatStore.addMessage({
        content,
        sender: 'user',
        status: 'sending',
        ...turnMetadata(options), // #20113
      }, originSessionId)
      if (!userMessageId) {
        throw new Error('Failed to add user message — no current session')
      }

      let lastError: Error | null = null
      let accepted = false // the server has answered this message at least once

      // Retry mechanism for message sending
      for (let attempt = 1; attempt <= this.retryAttempts; attempt++) {
        if (attempt > 1 && (await sent.replaced())) break // #16805: a retry would replace the newer message's turn
        try {
          // Send to backend with timeout and retry logic
          // Issue #6313: Route through requestQueue for concurrency backpressure
          const chatId = originSessionId!
          const response = await requestQueue.enqueue({
            fn: () => this.sendMessageWithRetry({
              message: content,
              chatId,
              options: options || {}
            }, attempt),
            priority: 'high',
            dedupeKey: `chat-send-${chatId}-${userMessageId}-${attempt}`, // a later message is its own request (#16805)
          })

          accepted = true
          sent.answered(true)
          // Update user message status to sent
          this.chatStore.updateMessage(userMessageId, { status: 'sent' }, originSessionId)

          // Invalidate chat list cache since we added a new message
          apiClient.invalidateCache()

          // Handle response based on type
          if (response.type === 'streaming') {
            await this.handleStreamingResponse(response.response!, originSessionId, true, sent.replaced)
          } else {
            this.handleJsonResponse(response.data, originSessionId)
          }

          return userMessageId // Success, exit retry loop

        } catch (error: unknown) {
          lastError = error instanceof Error ? error : Object.assign(new Error(extractErrorMessage(error, i18n.global.t('common.unknownError'))), { cause: error }) // cause keeps a non-Error rejection's type
          logger.warn(`Message send attempt ${attempt}/${this.retryAttempts} failed:`, lastError.message)
          // #23167: another company's chat is closed, never retried, and the send FAILS (the composer restores the draft)
          if (await closeOnCompanyRefusal(error, originSessionId, this.chatStore, () => this.loadChatSessions(true),
            (m) => this.getAppStore()?.setGlobalError(m))) {
            this.chatStore.updateMessage(userMessageId, { status: 'error' }, originSessionId)
            throw new CompanyRefusalHandled()
          }
          if (await sent.replaced()) break

          if (attempt < this.retryAttempts) {
            // Wait before retrying
            await new Promise(resolve => setTimeout(resolve, this.retryDelay * attempt))

            // Update user message with retry status
            this.chatStore.updateMessage(userMessageId, {
              status: 'sending',
              metadata: { retrying: true, attempt: attempt + 1 }
            }, originSessionId)
          }
        }
      }

      // #16805: a replaced message's turn did not fail; one the server never answered still did not arrive
      if (await sent.replaced()) {
        this.chatStore.updateMessage(userMessageId, { status: accepted ? 'sent' : 'error' }, originSessionId)
        return userMessageId
      }

      // All retry attempts failed
      this.chatStore.updateMessage(userMessageId, { status: 'error' }, originSessionId)

      // Add helpful error message for user
      this.chatStore.addMessage({
        content: i18n.global.t('chat.errors.sendFailedAfterRetries', {
          attempts: this.retryAttempts,
          error: lastError?.message || 'Unknown error'
        }),
        sender: 'system',
        type: 'utility'
      }, originSessionId)

      throw lastError || new Error('Failed to send message')

    } catch (error: unknown) {
      // user-friendly message, except a company refusal already shown to the person was already shown to the person (closeOnCompanyRefusal)
      if (!(error instanceof CompanyRefusalHandled)) this.getAppStore()?.setGlobalError(sendErrorText(error))
      throw error
    } finally {
      // #21357: typing belongs to the chat that sent; another open chat keeps its own indicator
      sent?.answered(false) // no effect once accepted
      if (registered) this._activeStreams.end(originSessionId)
      this.syncTyping(originSessionId)
    }
  }

  /** An answer runs in the chat, or an approval waits there. */
  private isBusy(sessionId: string): boolean {
    return this._activeStreams.has(sessionId) || this.chatStore.isPendingApproval(sessionId)
  }

  /** #21357: the open chat shows typing while it has a generating operation that is not paused for approval. */
  syncTyping(sessionId: string | undefined): void {
    if (!this.isOpenChat(sessionId)) return
    const generating = (this._activeStreams.isMaking && !this.chatStore.currentSession)
      || (sessionId !== undefined && this._activeStreams.has(sessionId) && !this.chatStore.isPendingApproval(sessionId))
    this.chatStore.setTyping(generating)
  }

  /** Count `sessionId` as streaming while `run` (a resume POST plus its reply) is in flight; then recompute typing. */
  async withActiveStream<T>(sessionId: string, run: () => Promise<T>): Promise<T> {
    this._activeStreams.begin(sessionId)
    try {
      return await run()
    } finally {
      this._activeStreams.end(sessionId)
      this.syncTyping(sessionId)
    }
  }

  /** #21357: true when `sessionId` is unknown (legacy callers) or is the chat currently open. */
  private isOpenChat(sessionId: string | undefined): boolean {
    return sessionId === undefined || this.chatStore.currentSessionId === sessionId
  }

  private async sendMessageWithRetry(
    request: SendMessageRequest,
    attempt: number
  ): Promise<{ type: string; response?: Response; data?: ChatJsonResponseData }> {
    try {
      // FIXED: Pass options parameter to preserve attachments and metadata
      return await chatRepository.sendMessage(request.message, request.chatId, request.options)
    } catch (error: unknown) {
      const errMsg = extractErrorMessage(error, i18n.global.t('common.unknownError'))
      const errStatus = (error as { status?: number }).status
      // Enhanced error context for debugging
      logger.error(`Chat message send attempt ${attempt} failed:`, {
        error: errMsg,
        status: errStatus,
        chatId: request.chatId,
        messageLength: request.message?.length,
        hasAttachments: Array.isArray((request.options as Record<string, unknown>)?.attachments),
        attempt
      })

      // If it's a 422 validation error, don't retry
      if (errStatus === 422) {
        // #12401: keep .status on the re-wrapped error so the outer sendErrorText()
        // categorizes it as invalidFormat, not the generic sendFailed (which would double-wrap the detail).
        throw Object.assign(
          new Error(i18n.global.t('chat.errors.invalidFormatDetail', { error: errMsg })),
          { status: 422 }
        )
      }

      // If it's a network error, add context
      const errName = (error as { name?: string }).name
      const errCode = (error as { code?: string }).code
      if (errName === 'NetworkError' || errCode === 'NETWORK_ERROR') {
        // #12401: keep name==='NetworkError' on the re-wrapped error so the outer
        // sendErrorText() surfaces networkFailed, not the generic sendFailed.
        throw Object.assign(
          new Error(i18n.global.t('chat.errors.networkFailedRetry')),
          { name: 'NetworkError' }
        )
      }

      throw error
    }
  }

  private flushStreamUpdate(): void {
    this._throttle.flush()
  }

  /** Consume an SSE reply; resolves true when it carried an `error` event (HTTP 200 is not success, #21022). */
  async handleStreamingResponse(
    response: Response,
    sessionId: string | undefined = this.chatStore.currentSessionId ?? undefined, // #21357: bound once, at start
    registered = false, // the caller already counts this stream (sendMessage registers before the POST)
    replaced: SentMessage['replaced'] = async () => false // the server accepted a later message of this chat (#16805)
  ): Promise<boolean> {
    const streamState: StreamState = { reportedError: false, sessionId, frames: new DeltaAssembler() } // per stream: overlapping streams must not share it
    const reader = response.body?.getReader()
    if (!reader) {
      throw new Error('No response stream available')
    }

    // Issue #680: Agent Zero Pattern - Track messages by stable backend ID
    // Backend sends cumulative content with stable message_id - we just replace
    const messageIdMap = new Map<string, string>() // backend_id -> frontend_id
    let fallbackMessageId: string | null = null // For messages without backend ID

    if (!registered) this._activeStreams.begin(sessionId)

    try {
      logger.debug('Starting to read streaming response (Agent Zero pattern)')

      await readSseLines(reader, (line) => { // one reader for every SSE stream (#23260)
        if (line.startsWith('data: ')) {
          fallbackMessageId = this._processStreamLine(line, messageIdMap, fallbackMessageId, streamState)
        }
      })
      streamState.frames.reportUnfinished()
      logger.debug('Stream completed')

      this._finalizeStreamMessages(messageIdMap, fallbackMessageId, sessionId)

    } catch (error) {
      logger.error('Streaming response error:', error)
      if (await replaced()) {
        this._finalizeStreamMessages(messageIdMap, fallbackMessageId, sessionId) // keeps what had arrived
      } else if (fallbackMessageId) {
        this.chatStore.updateMessage(fallbackMessageId, {
          content: 'Response was interrupted due to an error.',
          status: 'error'
        }, sessionId)
      }
      throw error
    } finally {
      if (!registered) {
        this._activeStreams.end(sessionId)
        this.syncTyping(sessionId) // the restored indicator must not outlive its stream
      }
      reader.releaseLock()
    }
    return streamState.reportedError
  }

  private _processStreamLine(
    line: string,
    messageIdMap: Map<string, string>,
    fallbackMessageId: string | null,
    streamState: StreamState = { reportedError: false, frames: new DeltaAssembler() }
  ): string | null {
    const sid = streamState.sessionId // #21357: every write below targets the originating chat
    try {
      const jsonStr = line.slice(6).trim()
      if (!jsonStr) return fallbackMessageId

      const data = JSON.parse(jsonStr)
      logger.debug('Received stream data:', data.type || 'unknown')

      if (data.type === 'start') {
        logger.debug('Stream started:', data.session_id)
        return fallbackMessageId
      }
      if (data.type === 'end' || data.type === 'cancelled') { // #17829: a stopped turn keeps its shown text
        logger.debug('Stream ended:', data.type)
        return fallbackMessageId
      }
      if (showStreamNotice(data.type, data.metadata)) return fallbackMessageId // #20195, #17820: a toast, no bubble
      if (data.type === 'segment_complete') {
        logger.debug(`Segment complete: ${data.metadata?.completed_type}`)
        const backendId = data.metadata?.message_id
        if (backendId && messageIdMap.has(backendId)) {
          this.chatStore.updateMessage(messageIdMap.get(backendId)!, { status: 'sent' }, sid)
        }
        return fallbackMessageId
      }

      if (data.type === 'error') {
        logger.error('Stream error:', data.content)
        streamState.reportedError = true
        const errorMsgId = fallbackMessageId || this.chatStore.addMessage({
          content: '',
          sender: 'assistant'
        }, sid)
        if (!errorMsgId) return fallbackMessageId
        this.chatStore.updateMessage(errorMsgId, {
          content: streamErrorText(data),
          status: 'error'
        }, sid)
        return fallbackMessageId
      }

      if (!data.content && data.type !== 'command_approval_request') {
        const key = data.metadata?.message_id || data.id
        if (!data.metadata?.content_mode || !(key ? messageIdMap.has(key) : fallbackMessageId)) {
          streamState.frames.consumeEmpty(key, data)
          return fallbackMessageId
        }
      }

      // Map backend type to frontend type (must be before addMessage to set type immediately,
      // preventing the 80ms throttle window where the message appears as 'response' then
      // disappears when the real type is applied — issue #1364)
      const messageType = mapMessageType(data.type, data.metadata?.message_type)

      // Agent Zero Pattern: Use backend message_id for stable identity
      const backendMessageId = data.metadata?.message_id || data.id
      let frontendMessageId: string
      // #23258: delta appends, final/replace/cumulative replace; null = buffered, duplicate or after final, so no bubble
      const content = data.type === 'command_approval_request' ? '' : streamState.frames.apply(backendMessageId, data.type === 'system' ? translatedFrame(data) : data)
      if (content === null) return fallbackMessageId

      if (backendMessageId && messageIdMap.has(backendMessageId)) {
        frontendMessageId = messageIdMap.get(backendMessageId)!
      } else if (!backendMessageId && fallbackMessageId) {
        // No backend ID but we already have a fallback — reuse it
        // Prevents duplicate messages when chunks lack message_id
        frontendMessageId = fallbackMessageId as string
      } else {
        // New message - create it with type set immediately to prevent filter flicker (#1364)
        const sender = data.type === 'terminal_output' ? 'system' : 'assistant'
        frontendMessageId = this.chatStore.addMessage({
          content: '',
          sender,
          type: messageType,
          // #11843: persist the backend message id so a later poll / live-event
          // echo of this reply dedups against it instead of double-rendering.
          ...(backendMessageId ? { message_id: backendMessageId } : {})
        }, sid) as string
        if (!frontendMessageId) return fallbackMessageId // #21357: originating chat is gone: drop the stream's writes
        if (backendMessageId) {
          messageIdMap.set(backendMessageId, frontendMessageId)
        }
        // #16805: a `system` line is its own entry, so a later `error` of this stream does not overwrite it
        if (data.type !== 'system') fallbackMessageId = frontendMessageId
      }

      if (data.type === 'command_approval_request') {
        // #21357: typing is the open chat's; the approval flag is per chat, so it lands on the stream's own
        if (this.isOpenChat(sid)) this.chatStore.setTyping(false)
        // Issue #680: Set pending approval flag to prevent polling race conditions
        this.chatStore.setPendingApproval(true, sid)
        this.chatStore.updateMessage(frontendMessageId, {
          content: data.content || 'Command approval required',
          type: 'command_approval_request',
          metadata: {
            ...data.metadata,
            requires_approval: true
            // Note: approval_status is NOT set here - it's only set after user action
            // This allows the template to show approval buttons when !approval_status
          }
        }, sid)
        return fallbackMessageId
      }

      // Issue #1312: throttle store updates to ~12fps instead of per chunk (200+ re-renders -> ~20 per response)
      this._throttle.schedule({ sessionId: sid, messageId: frontendMessageId, content, type: messageType, metadata: streamMetadata(data.type, data.metadata) })

      // Issue #1312: Throttle preview extraction to max every 200ms
      if (content && this.chatStore.isTyping && this.isOpenChat(sid)) {
        this._throttle.schedulePreview(content, messageType, sid)
      }

    } catch (e) {
      logger.warn('Failed to parse stream data:', { line, error: e })
    }

    return fallbackMessageId
  }

  private _finalizeStreamMessages(
    messageIdMap: Map<string, string>,
    fallbackMessageId: string | null,
    sessionId?: string
  ): void {
    // Issue #1312: Flush any remaining buffered update before finalization
    // #21357: the preview timer is shared; another running stream still needs it
    this._throttle.finish(this._activeStreams.total > 1)

    // Issue #1302: Finalize all messages and clean up truly empty ones
    // Check displayable content (after stripping internal tags) not raw content
    // to prevent deleting messages that have visible text between tags
    const allIds = [...messageIdMap.values()]
    if (fallbackMessageId && !allIds.includes(fallbackMessageId)) {
      allIds.push(fallbackMessageId)
    }

    for (const frontendId of allIds) {
      const owner = sessionId === undefined
        ? this.chatStore.currentSession
        : this.chatStore.sessions.find(s => s.id === sessionId) // #21357
      const msg = owner?.messages.find(m => m.id === frontendId)
      if (!msg) continue

      // `true` = strip a truncated marker ANYWHERE, not only at end-of-string.
      // This site was unanchored while the other two were anchored; the option
      // keeps that difference explicit instead of silently resolving it (#18065).
      const displayContent = stripBracketTags(msg.content || '', true).trim()

      if (displayContent) {
        if (msg.status !== 'error') {
          this.chatStore.updateMessage(frontendId, { status: 'sent' }, sessionId)
        }
      } else {
        this.chatStore.deleteMessage(frontendId, sessionId)
      }
    }
  }

  private handleJsonResponse(data: ChatJsonResponseData | undefined, sessionId?: string): void {
    if (!data) return
    // Add workflow messages first (thoughts, planning, debug, utility, sources)
    if (data.workflow_messages && Array.isArray(data.workflow_messages)) {
      data.workflow_messages.forEach((msg) => {
        this.chatStore.addMessage({
          content: msg.text || msg.content || '',
          sender: (msg.sender as 'user' | 'assistant' | 'system') || 'assistant',
          type: msg.type, // This enables filtering
          metadata: (msg.metadata || {}) as ChatMessage["metadata"]
        }, sessionId)
      })
    }

    // FIXED: Support both legacy (data.response) and new (data.content) formats
    // Backend streaming endpoint returns { success: true, data: { content: "...", role: "assistant", ... } }
    // Legacy format was: { response: "..." }
    const responseContent = data.response || data.content

    // Add final response with enhanced metadata.
    // #11843: route through addOrUpdateMessage keyed on the backend message id so
    // a later re-hydration / poll / live-event echo of the SAME reply reconciles
    // into this bubble instead of appending a duplicate. When the backend supplies
    // no id this behaves exactly like addMessage (a fresh id per distinct reply).
    if (responseContent) {
      const backendId = data.message_id || data.id
      this.chatStore.addOrUpdateMessage({
        ...(backendId ? { id: backendId, message_id: backendId } : {}),
        content: responseContent,
        sender: 'assistant',
        type: 'response', // Mark as final response
        metadata: {
          model: data.model,
          tokens: data.tokens_used,
          duration: data.response_time || data.processing_time,
        } as ChatMessage["metadata"]
      }, sessionId)
    }
  }

  // Enhanced session operations with error handling
  // #12685: optional metadata is forwarded to the backend as-is so callers
  // (e.g. CeoChatView) can stamp company_id and session_kind on creation, instead of the title being the only
  // signal, which let agent conversations leak into the general list. #24031: a caller that names nothing still
  // starts the chat for the company whose page is open.
  async createNewSession(title?: string, metadata = companyMetadata(this.chatStore.activeChatContext), isCurrent: () => boolean = () => true): Promise<string> {
    // MVA-164: Client-mint UUID before any API call (server-round-trip-first pattern)
    const sessionId = crypto.randomUUID()
    const surface = currentSurfaceKey() // #23167: the chat belongs to the surface that asked, whatever page it ends on
    try {
      await chatRepository.createNewChat(title, metadata, sessionId)
      logger.debug('New chat session created on backend:', sessionId)
    } catch (error) {
      // Backend create failed - don't create local session if backend fails
      logger.error('Failed to create chat session on backend:', error)
      this.getAppStore()?.setGlobalError(i18n.global.t('chat.errors.createFailed', { error: extractErrorMessage(error, i18n.global.t('common.unknownError')) }))
      throw error
    }

    // Backend succeeded - now create the local session with the same UUID
    adoptCreatedSession(this.chatStore, title, sessionId, surface, !isCurrent(), metadata)

    return sessionId
  }

  /** Reload the list; `keepOpen` reopens the open chat if still listed (#21997). */
  async loadChatSessions(keepOpen = false): Promise<void> {
    const [seq, held] = [++this._listSeq, new Set(this.chatStore.sessions.map((s) => s.id))]
    try {
      const named = this.chatStore.activeChatContext?.company_id
      const sessions = await chatRepository.getChatList(named)
      if (seq !== this._listSeq) return // a newer load started: this response is stale, never clear for it
      // #16905: the scope (Company OS names one; /chat none) changed mid-request, so this is another list
      if (this.chatStore.activeChatContext?.company_id !== named)
        return this.loadChatSessions(keepOpen)
      const open = keepOpen ? this.chatStore.currentSessionId : null

      const listed = new Set(Array.isArray(sessions) ? sessions.map((s) => s.id) : [])
      clearForReload(this.chatStore, held, (id) => listed.has(id) && this.isBusy(id)) // clear first: no duplicates
      if (Array.isArray(sessions)) {
        importLoadedSessions(this.chatStore, sessions)
        this.syncTyping(this.chatStore.currentSessionId ?? undefined) // clearing the list ends it; a running answer has it back
        logger.debug(`Loaded ${sessions.length} chat sessions`)
        // Not a busy chat that stayed open: switching to it again would empty its preview (#24051)
        if (open && listed.has(open) && !(this.isOpenChat(open) && this.isBusy(open))) await this.switchToSession(open)
      } else {
        logger.warn('getChatList() returned non-array value:', sessions)
      }

    } catch (error: unknown) {
      logger.error('Failed to load chat sessions:', error)
      // Don't throw error, allow app to continue with local sessions
      this.getAppStore()?.setGlobalError(i18n.global.t('chat.errors.loadSessionsFailed', { error: extractErrorMessage(error, i18n.global.t('common.unknownError')) }))
    }
  }

  /** A failure is shown to the person; a `background` one is thrown, so that the poller backs off (#23996). */
  async loadChatMessages(sessionId: string, { background = false } = {}): Promise<void> {
    try {
      // Issue #680: skip while streaming or pending approval (polling data may be stale)
      if (this.chatStore.isTyping) {
        logger.debug(`Skipping message load - streaming in progress (isTyping=true)`)
        return
      }
      if (this.chatStore.hasPendingApproval) {
        logger.debug(`Skipping message load - pending approval (hasPendingApproval=true)`)
        return
      }

      logger.debug(`Loading messages for session: ${sessionId}`)
      const openBefore = this.chatStore.currentSessionId
      // Update session with loaded messages
      const session = this.chatStore.sessions.find(s => s.id === sessionId)
      const loaded = await chatRepository.getChatMessages(sessionId)
      // #21022: a poll never replaces a question the person has not answered yet
      const messages = session ? keepUnansweredQuestions(session.messages, loaded) : loaded
      if (session) {
        // Issue #1371: Never replace local messages with empty/fewer backend messages: the poller can get []
        // before the backend has persisted the streaming response.
        const held = withoutContextSummary(session.messages) // #23911: the page's own summary is not history
        if (this.isBusy(sessionId)) { // #24051: a message was sent here while the history was on its way
          logger.debug('Skipping update - an answer or an approval began during the load')
        } else if (messages.length === 0 && held.length > 0) {
          logger.debug('Skipping update - backend returned empty but local has messages')
        } else if (messages.length < held.length) {
          logger.debug(`Skipping update - backend has fewer messages (${messages.length}) than local (${held.length})`)
        } else {
          // Only update if message count or last message content changed
          const lastExisting = held[held.length - 1]
          const lastNew = messages[messages.length - 1]
          const hasChanges = held.length !== messages.length || lastExisting?.content !== lastNew?.content

          if (hasChanges) {
            logger.debug(`Updating messages (${held.length} -> ${messages.length})`)
            session.messages = keepContextSummary(session.messages, messages) as typeof session.messages
          } else {
            logger.debug(`No message changes, skipping update`)
          }
        }

        // Not if another chat was opened during the load: the person's newer choice stays (#24031)
        if (openBefore !== sessionId && this.chatStore.currentSessionId === openBefore) {
          this.chatStore.switchToSession(sessionId)
        }
      } else {
        // #6766: session list may not be loaded yet during startup race.
        // Downgrade to warn — the caller will retry once sessions are populated.
        logger.warn(`Session ${sessionId} not found in store (may still be loading)`)
      }

    } catch (error: unknown) {
      logger.error('Failed to load messages:', error)
      if (background) throw error
      this.getAppStore()?.setGlobalError(i18n.global.t('chat.errors.loadMessagesFailed', { error: extractErrorMessage(error, i18n.global.t('common.unknownError')) }))
    }
  }

  async saveChatSession(sessionId?: string): Promise<void> {
    const targetSessionId = sessionId || this.chatStore.currentSessionId
    if (!targetSessionId) return

    try {
      const session = this.chatStore.sessions.find(s => s.id === targetSessionId)
      if (!session) return

      // CRITICAL FIX Issue #259: Pass session title to backend for proper save
      await chatRepository.saveChatMessages({
        chatId: targetSessionId,
        messages: session.messages,
        name: session.title || ''
      })

      logger.debug('Chat session saved successfully:', targetSessionId)

    } catch (error: unknown) {
      logger.error('Failed to save chat session:', error)
      this.getAppStore()?.setGlobalError(i18n.global.t('chat.errors.saveFailed', { error: extractErrorMessage(error, i18n.global.t('common.unknownError')) }))
    }
  }

// ============================================================================
  // Session Facts Methods (Issue #547)
  // ============================================================================

  /**
   * Get facts created during a session for pre-deletion preview.
   * Issue #547: Allows users to see and select facts to preserve before deletion.
   */
  async getSessionFacts(sessionId: string) {
    try {
      return await chatRepository.getSessionFacts(sessionId)
    } catch (error: unknown) {
      logger.error('Failed to get session facts:', error)
      throw error
    }
  }

  /**
   * Mark selected facts as preserved before session deletion.
   * Issue #547: Preserved facts will not be deleted with the session.
   */
  async preserveSessionFacts(sessionId: string, factIds: string[], preserve: boolean = true) {
    try {
      return await chatRepository.preserveSessionFacts(sessionId, factIds, preserve)
    } catch (error: unknown) {
      logger.error('Failed to preserve session facts:', error)
      throw error
    }
  }

  async deleteChatSession(
    sessionId: string,
    fileAction?: 'delete' | 'transfer_kb' | 'transfer_shared',
    fileOptions?: Record<string, unknown>
  ): Promise<void> {
    // Step 1: Delete from the backend FIRST. Removing the chat locally is only safe
    // once the server confirms the delete — otherwise the client and server diverge
    // and the "deleted" chat reappears on reload (#12327).
    try {
      await chatRepository.deleteChat(sessionId, fileAction, fileOptions)
      if (fileAction) {
        logger.debug(`File action executed: ${fileAction}`, fileOptions)
      }
      logger.debug('Chat successfully deleted from backend:', sessionId)
    } catch (error: unknown) {
      const errStatus = (error as { status?: number }).status
      if (errStatus !== 404) {
        // #12327: the delete failed, so keep the chat in place and say so; never report a success that did not
        // happen. A refusal that names the kept files is shown by the caller, once (#24161).
        logger.error('Backend deletion failed; keeping chat locally:', error)
        if (!chatFilesKept(error)) this.getAppStore()?.setGlobalError(i18n.global.t('chat.errors.deleteFailed'))
        throw error
      }
      // 404 → the chat is already gone on the backend, so reconciling local state is
      // correct. Fall through to the local removal below.
      logger.warn('Chat not found on backend, reconciling local deletion:', sessionId)
    }

    // Step 2: Backend delete confirmed (or the chat was already gone) — remove it from
    // the local store and persisted state.
    try {
      const beforeCount = this.chatStore.sessions.length
      const openBefore = this.chatStore.currentSessionId

      this.chatStore.deleteSession(sessionId)

      const afterCount = this.chatStore.sessions.length
      if (afterCount < beforeCount) {
        logger.debug('Chat successfully deleted from store:', sessionId)

        // #24051: the chat that opens in its place gets its messages and its indicator, like one the person picks
        const next = this.chatStore.currentSessionId
        // In the background: when several are deleted, this one may be the next to go
        if (next && next !== openBefore) this.switchToSession(next, true).catch((e) => logger.debug('Not loaded:', e))

        await confirmDeletionPersisted(sessionId)
      } else {
        logger.warn('Store deletion did not reduce session count - session may not have existed')
      }

      logger.debug(`Chat session ${sessionId} successfully deleted`)
    } catch (error: unknown) {
      logger.error('Store deletion failed:', error)
      this.getAppStore()?.setGlobalError(i18n.global.t('chat.errors.deleteFailed'))
      throw new Error(`Failed to delete chat from local storage: ${extractErrorMessage(error, i18n.global.t('common.unknownError'))}`)
    }
  }

  // Settings operations
  updateChatSettings(settings: Partial<Record<string, unknown>>): void {
    this.chatStore.updateSettings(settings)
  }

  // UI operations
  toggleSidebar(): void {
    this.chatStore.toggleSidebar()
  }

  async switchToSession(sessionId: string, background = false): Promise<void> {
    logger.debug(`Switching to session: ${sessionId}`)
    this.chatStore.switchToSession(sessionId)
    // #21357: the store resets typing on a switch; a chat whose stream is still running gets its indicator back
    if (this._activeStreams.has(sessionId) && !this.chatStore.isPendingApproval(sessionId)) this.chatStore.setTyping(true)
    logger.debug('Calling loadChatMessages...')
    // Load messages from backend when switching sessions
    await this.loadChatMessages(sessionId, { background })
    logger.debug(`Switch complete, currentSessionId: ${this.chatStore.currentSessionId}`)
  }

  updateSessionTitle(sessionId: string, title: string): void {
    this.chatStore.updateSessionTitle(sessionId, title)
  }

  async resetChat(): Promise<void> {
    try {
      await chatRepository.resetChat()

      if (this.chatStore.currentSessionId) {
        const session = this.chatStore.sessions.find(s => s.id === this.chatStore.currentSessionId)
        if (session) {
          session.messages = []
        }
      }

    } catch (error: unknown) {
      this.getAppStore()?.setGlobalError(i18n.global.t('chat.errors.resetFailed', { error: extractErrorMessage(error, i18n.global.t('common.unknownError')) }))
      throw error
    }
  }

  // Message management
  deleteMessage(messageId: string): void {
    this.chatStore.deleteMessage(messageId)
  }

  editMessage(messageId: string, newContent: string): void {
    this.chatStore.updateMessage(messageId, { content: newContent })
  }

  // Export/Import operations
  exportChatSession(sessionId: string): ChatSession | null {
    return this.chatStore.exportSession(sessionId)
  }

  importChatSession(session: ChatSession): void {
    this.chatStore.importSession(session)
  }

  // Cleanup operations with confirmation
  async clearAllChats(): Promise<void> {
    try {

      // Note: cleanupAllChatData doesn't exist in repository, clearing from store only
      this.chatStore.clearAllSessions()

      logger.debug('All chats cleared successfully')

    } catch (error: unknown) {
      this.getAppStore()?.setGlobalError(i18n.global.t('chat.errors.clearFailed', { error: extractErrorMessage(error, i18n.global.t('common.unknownError')) }))
      throw error
    }
  }

  async resetCurrentChat(): Promise<void> {
    return this.resetChat()
  }

  // Enhanced validation helpers
  validateMessage(content: string): { valid: boolean; error?: string } {
    if (!content || typeof content !== 'string') {
      return { valid: false, error: 'Message must be a string' }
    }

    const trimmed = content.trim()
    if (!trimmed) {
      return { valid: false, error: 'Message cannot be empty' }
    }

    if (trimmed.length > 4000) {
      return { valid: false, error: 'Message too long (max 4000 characters)' }
    }

    if (trimmed.length < 1) {
      return { valid: false, error: 'Message must contain at least 1 character' }
    }

    return { valid: true }
  }

  // Enhanced statistics
  getChatStatistics(): {
    totalSessions: number
    totalMessages: number
    averageMessagesPerSession: number
    oldestSession?: Date
    newestSession?: Date
    errorCount: number
    successfulSessions: number
  } {
    const sessions = this.chatStore.sessions
    const totalSessions = sessions.length
    const totalMessages = sessions.reduce((sum, session) => sum + session.messages.length, 0)
    const errorCount = sessions.reduce((sum, session) =>
      sum + session.messages.filter(msg => msg.status === 'error').length, 0)
    const successfulSessions = sessions.filter(session =>
      session.messages.some(msg => msg.sender === 'assistant')).length

    const dates = sessions.map(s => s.createdAt).sort()

    return {
      totalSessions,
      totalMessages,
      averageMessagesPerSession: totalSessions > 0 ? totalMessages / totalSessions : 0,
      oldestSession: dates.length > 0 ? dates[0] : undefined,
      newestSession: dates.length > 0 ? dates[dates.length - 1] : undefined,
      errorCount,
      successfulSessions
    }
  }

  // Connection test method
  async testConnection(): Promise<boolean> {
    try {

      // Try to create a minimal chat session
      const testResponse = await chatRepository.createNewChat('Connection Test')

      // Clean up the test session if successful
      if (testResponse?.id) {
        try {
          await chatRepository.deleteChat(testResponse.id)
        } catch {
          // Ignore cleanup errors
        }
      }

      logger.debug('Connection test successful')
      return true

    } catch (error) {
      logger.error('Connection test failed:', error)
      return false
    }
  }

  /**
   * Submit a user approval decision for an agent-loop sensitive operation (#4092).
   *
   * Publishes an APPROVAL_RESPONSE via the LiveEventService WebSocket so the
   * backend ``AgentLoop._request_approval()`` polling loop can pick it up.
   *
   * @param approvalId   - Correlation ID from the APPROVAL_REQUIRED event
   * @param approved     - True to allow the operation, false to deny it
   * @param comment      - Optional human comment attached to the decision
   * @returns true if the decision was delivered to the WebSocket, false otherwise
   */
  /**
   * Issue #4431: Push local-only sessions to the backend before bidirectional sync.
   *
   * After receiving the backend session list, any local session that has real messages
   * and is absent from the backend is POSTed (created + messages saved) so it survives
   * the subsequent syncSessionsWithBackend() call. A chat that has a company or is `unlisted` came from
   * the backend: pushing it would copy the conversation into a chat without the company (#24031).
   * @param backendSessionIds - Set of session IDs already present on the backend
   */
  async pushLocalOnlySessions(backendSessionIds: Set<string>): Promise<void> {
    const localOnly = this.chatStore.sessions.filter(
      (s: ChatSession) => !backendSessionIds.has(s.id) && !s.companyId && !s.unlisted && s.messages.length > 0
    )
    if (localOnly.length === 0) return

    logger.debug(`[Issue #4431] Pushing ${localOnly.length} local-only session(s) to backend`)

    await Promise.allSettled(
      localOnly.map(async (session: ChatSession) => {
        try {
          const newSession = await chatRepository.createNewChat(session.title)
          const backendId = newSession?.id ?? session.id
          await chatRepository.saveChatMessages({
            chatId: backendId,
            messages: session.messages,
            name: session.title || ''
          })
          logger.debug(`[Issue #4431] Pushed local session ${session.id} to backend as ${backendId}`)
        } catch (error) {
          logger.warn(`[Issue #4431] Failed to push local session ${session.id}:`, error)
        }
      })
    )
  }

  /**
   * Submit a user approval decision for an agent-loop sensitive operation (#4092 #4952).
   *
   * Calls POST /api/agent-terminal/tools/approve/{approvalId} so the backend
   * _request_approval() pub/sub loop receives an APPROVAL_RESPONSE event.
   *
   * Prefer the useToolApproval() composable for Vue components — this method
   * exists for non-component callers (e.g. Slack webhook relay).
   *
   * Returns a Promise that resolves to true on success, false on HTTP error.
   */
  async submitApprovalDecision(
    approvalId: string,
    approved: boolean,
    comment?: string,
    taskId?: string
  ): Promise<boolean> {
    try {
      // Lazy import to avoid circular dependency at module load time
      const { fetchWithAuth } = await import('@/utils/fetchWithAuth')
      const appConfig = (await import('@/config/AppConfig.js')).default
      const { getApiBase } = await import('@/config/ssot-config')

      const resolvedTaskId = taskId ?? this.chatStore.currentSessionId ?? null
      const url = await appConfig.getApiUrl(
        `${getApiBase()}/agent-terminal/tools/approve/${encodeURIComponent(approvalId)}`
      )
      const response = await fetchWithAuth(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ approved, comment: comment ?? null, task_id: resolvedTaskId }),
      })
      if (!response.ok) {
        logger.error(
          'submitApprovalDecision: server returned %d for approval_id=%s',
          response.status,
          approvalId,
        )
        return false
      }
      logger.debug('submitApprovalDecision: approval_id=%s approved=%s', approvalId, approved)
      return true
    } catch (err) {
      logger.error('submitApprovalDecision: unexpected error:', err)
      return false
    }
  }
}
