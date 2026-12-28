// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { getBackendUrl, getApiBase } from '@/config/ssot-config'
import { HttpError } from '@autobot/ui'
import type { ChatListEntry } from './sessionDates'
import { fetchChatList } from './sessionList'
import appConfig from '@/config/AppConfig.js'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { silenceLimit } from '@/utils/silenceLimit'
import { clearStoredAuth } from '@/utils/authToken'
import { isNoticeType, storedMessageText } from '@/utils/attachmentNotice'
import { withoutContextSummary } from '@/utils/contextSummary'
import { readSseLines, sseData } from '@/utils/sseReader'
import { toSource, type StoredSource } from '@/utils/messageCitations'
import type { ApiResponse } from '@/types/models'
import type { ChatMessage } from '@/types/api'

/**
 * Minimal per-request config mirroring the subset of axios options this
 * repository relied on (#12363 Phase 2 — axios retired for fetchWithAuth).
 */
interface RequestConfig {
  params?: Record<string, string>
  timeout?: number
}

// Create scoped logger for ChatRepository
const logger = createLogger('ChatRepository')

// Issue #2066: ChatMessage is now the canonical type from types/api.ts.
// Re-exported here for backward compatibility with models/repositories/index.ts.
export type { ChatMessage } from '@/types/api'

export interface ChatSession {
  id: string
  title?: string
  messages: ChatMessage[]
  created_at: string
  updated_at: string
}

export interface ChatStreamResponse {
  content: string
  done: boolean
  metadata?: {
    model?: string
    tokens?: number
    duration?: number
  }
}

/**
 * Options for sending chat messages
 * Supports file attachments and additional metadata
 */
export interface SendMessageOptions {
  /** File IDs from conversation-files API to attach to this message */
  attachments?: string[]
  /** Additional metadata to include with the message */
  metadata?: Record<string, unknown>
  /** Allow any additional options to be passed through */
  [key: string]: unknown
}

/**
 * Response type for sendMessage - supports both streaming and non-streaming
 */
export interface SendMessageResponse {
  type: 'streaming' | 'buffered'
  response?: Response  // For streaming responses
  data?: Record<string, unknown>  // For buffered responses (backward compatibility)
}

/**
 * Issue #547: Session fact for pre-deletion preview
 */
export interface SessionFact {
  id: string
  content: string
  full_content: string
  category: string
  tags: string[]
  important: boolean
  preserve: boolean
  created_at?: string
}

/**
 * Issue #547: Response from getSessionFacts endpoint
 */
export interface SessionFactsResponse {
  status: string
  session_id: string
  fact_count: number
  facts: SessionFact[]
}

/**
 * Issue #547: Response from preserveSessionFacts endpoint
 */
export interface PreserveFactsResponse {
  status: 'success' | 'partial'
  session_id: string
  updated_count: number
  failed_count: number
  errors?: string[]
}

/**
 * Issue #547: KB cleanup result from session deletion
 */
export interface KBCleanupResult {
  facts_deleted: number
  facts_preserved: number
  cleanup_error?: string | null
}

/** RAG or tool-step source persisted at the top level of a backend message (#4448, #21976). */
type BackendRagSource = StoredSource

/** Minimal message shape returned by the backend get-session endpoint */
interface BackendMessageEntry {
  id?: string
  sender?: string
  text?: string
  content?: string
  timestamp?: string
  messageType?: string
  type?: string
  metadata?: Record<string, unknown>
  rawData?: Record<string, unknown>
  /** Issue #4448: RAG retrieval sources persisted alongside the message. */
  sources?: BackendRagSource[]
}

/**
 * Repository for chat-related API operations
 * Handles communication with backend chat endpoints
 */
export class ChatRepository {
  private baseURL: string
  /** Request timeout for chat operations (ms). */
  private static readonly REQUEST_TIMEOUT_MS = 60000

  constructor(baseURL?: string) {
    this.baseURL = baseURL || import.meta.env.VITE_API_URL || getBackendUrl()
  }

  /**
   * Send chat message with proper SSE streaming support using fetch API
   *
   * @param message - Message content to send
   * @param chatId - Optional chat session ID
   * @param options - Optional attachments and metadata
   * @returns Streaming response or buffered response depending on backend
   */
  async sendMessage(
    message: string,
    chatId?: string,
    options?: SendMessageOptions | Record<string, unknown>
  ): Promise<SendMessageResponse> {
    try {
      // Ensure we have a chat ID
      if (!chatId) {
        throw new Error('Chat ID is required for sending messages')
      }

      // Build metadata object from options
      const metadata: Record<string, unknown> = {}

      if (options) {
        // Include attachments if provided
        const opts = options as SendMessageOptions
        if (opts.attachments && opts.attachments.length > 0) {
          metadata.attachments = opts.attachments.filter((id) => typeof id === 'string') // server ids only (#20195)
        }

        // Merge any explicit metadata
        if (opts.metadata) {
          Object.assign(metadata, opts.metadata)
        }

        // Include any other options (excluding attachments and metadata to avoid duplication)
        Object.keys(options).forEach(key => {
          if (key !== 'attachments' && key !== 'metadata') {
            metadata[key] = (options as Record<string, unknown>)[key]
          }
        })
      }

      // Use native fetch API for proper SSE streaming support
      const url = `${this.baseURL}${getApiBase()}/chats/${chatId}/message`
      const response = await fetchWithAuth(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: message,
          context: metadata,
          stream_format: 'delta' // #23258: new text per frame, not the whole reply each time
        })
      })

      if (!response.ok) {
        const errorText = await response.text()
        throw new HttpError(response.status, errorText)
      }

      // Check if response is SSE streaming
      const contentType = response.headers.get('content-type')
      if (contentType && contentType.includes('text/event-stream')) {
        // Return streaming response for SSE
        return {
          type: 'streaming',
          response: response
        }
      } else {
        // Return buffered response for backward compatibility
        const data = await response.json()
        return {
          type: 'buffered',
          data: data
        }
      }
    } catch (error: unknown) {
      logger.error('Failed to send message:', error)
      throw error
    }
  }

  // Send streaming chat message
  async sendStreamingMessage(
    message: string,
    chatId?: string,
    onChunk?: (chunk: ChatStreamResponse) => void
  ): Promise<void> {
    try {
      // callRaw: typed contract key, base applied by the client (VITE_API_BASE_PATH). The stream body predates the
      // generated ChatMessage schema (content/role/session_id), so it is passed as written.
      const response = await apiClient.callRaw('post', '/api/chat', {
        body: { message, chat_id: chatId, stream: true } as never,
      })

      if (!response.ok) {
        throw new HttpError(response.status, response.statusText)
      }
      if (!response.body) {
        throw new Error('Streaming response has no readable body')
      }

      // The one SSE reader folds split frames (#23260)
      await readSseLines(response.body.getReader(), (line) => {
        const data = sseData(line)
        if (data === null || data === '[DONE]') return
        try {
          const parsed = JSON.parse(data)
          if (onChunk) onChunk(parsed)
        } catch (e) {
          logger.warn('Failed to parse streaming chunk:', e)
        }
      })
    } catch (error: unknown) {
      logger.error('Failed to send streaming message:', error)
      throw error
    }
  }

  // Create new chat session
  async createNewChat(
    title?: string,
    metadata?: Record<string, unknown>,
    id?: string,
  ): Promise<ChatSession> {
    try {
      // #6746: pass the client-minted UUID so backend's create_session uses
      // it as-is instead of minting a new one. Without this, frontend creates
      // local UUID-A but backend creates UUID-B, and any subsequent
      // /api/chats/{id}/message calls land in different sessions — that's the
      // root of #6745 "answer arrived in different session".
      const response = await this.post<{ data?: ChatSession } & Record<string, unknown>>(
        `${getApiBase()}/chat/sessions`,
        {
          id,
          title: title || 'New Chat',
          metadata: metadata || {}
        }
      )
      return (response.data?.data || response.data) as ChatSession
    } catch (error: unknown) {
      logger.error('Failed to create new chat:', error)
      throw error
    }
  }

  // Get chat sessions (alias for getChatList)
  async getSessions(): Promise<ChatListEntry[]> {
    return this.getChatList()
  }

  // Get list of all chat sessions (for compatibility with controller)
  async getChatList(companyId?: unknown): Promise<ChatListEntry[]> {
    try {
      return await fetchChatList(companyId)
    } catch (error: unknown) {
      logger.error('Failed to get chat list:', error)
      throw error // #16905: a failed list stays distinguishable from an empty one
    }
  }

  // Get single session by ID
  async getSession(sessionId: string): Promise<ChatSession> {
    try {
      const response = await this.get<ChatSession>(`${getApiBase()}/chat/sessions/${sessionId}`)
      return response.data
    } catch (error: unknown) {
      logger.error('Failed to get session:', error)
      throw error
    }
  }

  // Get messages for a chat session
  async getChatMessages(sessionId: string): Promise<ChatMessage[]> {
    try {
      logger.debug(`Fetching messages for session: ${sessionId}`)
      const response = await this.get<{
        messages?: BackendMessageEntry[]
        data?: { messages?: BackendMessageEntry[] }
      }>(`${getApiBase()}/chat/sessions/${sessionId}`)
      const data = response.data
      logger.debug(`Raw API response:`, JSON.stringify(data).substring(0, 200))

      // Backend returns messages in data.messages
      const backendMessages: BackendMessageEntry[] = data.data?.messages || data.messages || []
      logger.debug(`Backend returned ${backendMessages.length} messages`)

      // Transform backend message format to frontend format
      const messages = backendMessages.map((msg: BackendMessageEntry, index: number) => {
        // Issue #680: Normalize message type to prevent wrong badges
        // Backend may save raw types like 'llm_response_chunk' which need mapping
        const rawType = msg.messageType || msg.type || 'message'
        const normalizedType = this.normalizeMessageType(rawType)
        const transformed = {
          id: msg.id || msg.metadata?.message_id || msg.rawData?.message_id || `${msg.sender}-${msg.timestamp}-${index}`,
          message_id: msg.id, // #23911: the stored id only; `id` above may be made up here
          sender: this.normalizeSender(msg.sender),
          content: storedMessageText(msg),
          timestamp: new Date(msg.timestamp || new Date().toISOString()),
          type: normalizedType,
          // CRITICAL FIX: approval metadata is saved in rawData (old format) or metadata (new): check both
          metadata: msg.metadata || msg.rawData || {},
          // #4448, #21976: one reading of stored sources (unified entries and legacy knowledge-base ones)
          sources: Array.isArray(msg.sources) ? msg.sources.map((s) => toSource(s)) : []
        }
        logger.debug(`Message ${index + 1}: sender=${msg.sender} -> ${transformed.sender}, type=${rawType} -> ${normalizedType}, content length=${transformed.content.length}`)
        return transformed
      })

      logger.debug(`Transformed ${messages.length} messages, returning to controller`)
      return messages as ChatMessage[]
    } catch (error: unknown) {
      logger.error('Failed to get chat messages:', error)
      // An empty list would read as a chat without messages (#23996)
      throw error
    }
  }

  /**
   * Normalize backend message types to frontend display types.
   * Issue #680: Prevents wrong type badges from showing on loaded messages.
   *
   * Maps backend types like 'llm_response_chunk' to display types like 'response'.
   */
  private normalizeMessageType(type: string): string {
    if (!type) return 'response'

    // Map streaming types to 'response'
    if (type === 'response' || type === 'llm_response' || type === 'llm_response_chunk') {
      return 'response'
    }

    // Map known semantic types
    if (type === 'thought' || type.includes('thought')) return 'thought'
    if (type.includes('planning')) return 'planning'
    if (type.includes('debug')) return 'debug'
    if (type.includes('utility')) return 'utility'
    if (type.includes('source')) return 'sources'
    if (type.includes('json')) return 'json'
    if (type === 'command_approval_request' || type === 'human_question' || isNoticeType(type)) return type // #21022, #17820
    if (type === 'terminal_output' || type === 'terminal_command') return type

    // Default to 'message' for unrecognized types
    return 'message'
  }

  // Helper to normalize sender field from backend to frontend format
  private normalizeSender(sender: string | undefined): 'user' | 'assistant' | 'system' {
    if (!sender) return 'system'

    // Normalize terminal-related senders to 'system'
    if (sender === 'agent_terminal' || sender === 'terminal') {
      return 'system'
    }

    if (sender === 'user' || sender === 'assistant' || sender === 'system') {
      return sender as 'user' | 'assistant' | 'system'
    }

    return 'assistant' // Default fallback
  }

  // Delete chat session - ENHANCED: Support file_action and file_options
  async deleteChat(
    chatId: string,
    fileAction?: 'delete' | 'transfer_kb' | 'transfer_shared',
    fileOptions?: Record<string, unknown>
  ): Promise<unknown> {
    try {
      const params: Record<string, string> = {}
      if (fileAction) {
        params.file_action = fileAction
      }
      if (fileOptions) {
        params.file_options = JSON.stringify(fileOptions)
      }
      // Files are moved before the chat is deleted, so allow as long as an upload may take (#24161).
      const timeout = fileAction?.startsWith('transfer') ? appConfig.getTimeout('upload') : undefined
      const response = await this.delete(`${getApiBase()}/chat/sessions/${chatId}`, { params, timeout })
      return response.data || response
    } catch (error: unknown) {
      logger.error('Failed to delete chat:', error)
      throw error
    }
  }

  // Reset chat (clear current session)
  // Issue #552: Fixed path - backend uses /api/chat/reset
  async resetChat(): Promise<unknown> {
    try {
      const response = await this.post(`${getApiBase()}/chat/reset`)
      return response.data || response
    } catch (error: unknown) {
      logger.error('Failed to reset chat:', error)
      throw error
    }
  }

  // Get chat history (legacy endpoint)
  // Issue #552: Fixed path - backend uses /api/chat/sessions
  async getChatHistory(): Promise<{ messages: ChatMessage[] }> {
    try {
      const response = await this.get<{ messages: ChatMessage[] }>(`${getApiBase()}/chat/sessions`)
      return (response.data || response) as { messages: ChatMessage[] }
    } catch (error: unknown) {
      logger.warn('Failed to get chat history (legacy):', error)
      throw error // not an empty history (#23996)
    }
  }

  async saveChatMessages(params: { chatId: string; messages: ChatMessage[]; name?: string }): Promise<unknown> {
    try {
      // CRITICAL FIX Issue #259: the backend expects { data: { messages: [...], name: "..." } }
      const response = await this.post(`${getApiBase()}/chats/${params.chatId}/save`, {
        data: {
          messages: withoutContextSummary(params.messages), // #23911: the model would read a saved summary as a turn
          name: params.name || ''
        }
      })
      return response.data || response
    } catch (error: unknown) {
      logger.error('Failed to save chat messages:', error)
      throw error
    }
  }

  // ============================================================================
  // Session Facts API (Issue #547)
  // ============================================================================

  /**
   * Get all knowledge base facts created during a session.
   * Issue #547: Used for pre-deletion preview to let users select facts to preserve.
   */
  async getSessionFacts(sessionId: string): Promise<SessionFactsResponse> {
    try {
      // Issue #552: Fixed path - backend uses /api/chat-knowledge/chat/sessions/*
      const response = await apiClient.call(
        'get',
        '/api/chat-knowledge/chat/sessions/{session_id}/facts',
        { path: { session_id: sessionId } },
      )
      return response as unknown as SessionFactsResponse
    } catch (error: unknown) {
      logger.error('Failed to get session facts:', error)
      throw error
    }
  }

  /**
   * Mark selected facts as preserved/important before session deletion.
   * Issue #547: Facts marked as preserved will not be deleted with the session.
   */
  async preserveSessionFacts(
    sessionId: string,
    factIds: string[],
    preserve: boolean = true
  ): Promise<PreserveFactsResponse> {
    try {
      // Issue #552: Fixed path - backend uses /api/chat-knowledge/chat/sessions/*
      const response = await apiClient.call(
        'post',
        '/api/chat-knowledge/chat/sessions/{session_id}/facts/preserve',
        { path: { session_id: sessionId }, body: { fact_ids: factIds, preserve } },
      )
      return response as unknown as PreserveFactsResponse
    } catch (error: unknown) {
      logger.error('Failed to preserve session facts:', error)
      throw error
    }
  }

  // ==========================================================================
  // Request layer (#12363 Phase 2) — fetch-based, replaces the former axios
  // instance. Returns an ApiResponse<T> envelope (preserving the prior
  // `.data` access pattern) and keeps the previous behaviour: Bearer-token
  // injection (via fetchWithAuth), 60s timeout, throw-on-non-2xx, and
  // 401 -> clear-auth + redirect-to-login (#967).
  // ==========================================================================

  private async _request<T = unknown>(
    method: string,
    url: string,
    data?: unknown,
    config?: RequestConfig,
  ): Promise<ApiResponse<T>> {
    let fullUrl = `${this.baseURL}${url}`
    if (config?.params) {
      const query = new URLSearchParams(config.params).toString()
      if (query) fullUrl += `?${query}`
    }

    const silence = silenceLimit(config?.timeout ?? ChatRepository.REQUEST_TIMEOUT_MS)

    try {
      const init: RequestInit = {
        method,
        headers: { 'Content-Type': 'application/json' },
        signal: silence.signal,
      }
      if (data !== undefined) {
        init.body = JSON.stringify(data)
      }

      const response = silence.follow(await fetchWithAuth(fullUrl, init)) // bounds the body too (#23996)

      if (!response.ok) {
        let errorBody: unknown
        try {
          errorBody = await response.json()
        } catch {
          errorBody = await response.text().catch(() => undefined)
        }
        const error: HttpError & { response?: { status: number; data: unknown } } = new HttpError(response.status, response.statusText)
        error.response = { status: response.status, data: errorBody }
        throw error
      }

      const contentType = response.headers.get('content-type') || ''
      const body: unknown = contentType.includes('application/json')
        ? await response.json()
        : await response.text()
      silence.stop()

      return {
        data: body as T,
        ok: response.ok,
        status: response.status,
        statusText: response.statusText,
        headers: response.headers,
      }
    } catch (error: unknown) {
      silence.stop()
      logger.error('Request failed:', error)
      this._redirectOnUnauthorized(error)
      throw error
    }
  }

  /** Clear stored auth and redirect to login on a 401, mirroring the old interceptor (#967). */
  private _redirectOnUnauthorized(error: unknown): void {
    const status = (error as { response?: { status?: number } })?.response?.status
    if (
      status === 401 &&
      typeof window !== 'undefined' &&
      !window.location.pathname.includes('/login')
    ) {
      logger.warn('401 Unauthorized — clearing auth and redirecting to login')
      clearStoredAuth()
      const redirect = encodeURIComponent(window.location.pathname)
      window.location.href = `/login?redirect=${redirect}`
    }
  }

  private get<T = unknown>(url: string, config?: RequestConfig): Promise<ApiResponse<T>> {
    return this._request<T>('GET', url, undefined, config)
  }

  private post<T = unknown>(url: string, data?: unknown, config?: RequestConfig): Promise<ApiResponse<T>> {
    return this._request<T>('POST', url, data, config)
  }

  private delete<T = unknown>(url: string, config?: RequestConfig): Promise<ApiResponse<T>> {
    return this._request<T>('DELETE', url, undefined, config)
  }

  private put<T = unknown>(url: string, data?: unknown, config?: RequestConfig): Promise<ApiResponse<T>> {
    return this._request<T>('PUT', url, data, config)
  }
}

// Export singleton instance
export const chatRepository = new ChatRepository()
