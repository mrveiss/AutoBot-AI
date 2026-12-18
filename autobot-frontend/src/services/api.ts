// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// API Service Layer - TypeScript version with proper typing
import type {
  ApiResponse,
  ChatMessage,
  ChatSession,
  WorkflowApproval
} from '@/types/api'
import type {
  SessionInviteResponse,
  SessionRemoveResponse,
  SessionShareSecretResponse,
  SessionPresenceResponse,
  SessionEventsResponse,
  PendingInvitationResponse,
  MyInvitationsResponse,
  InvitationRespondResponse
} from '@/types/api-contract'
import apiClient from '@/utils/ApiClient'
import type { RequestOptions } from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { getApiBase } from '@/config/ssot-config'

// Create scoped logger for ApiService
const logger = createLogger('ApiService')

// #16460: re-exported so `useSessionCollaboration.ts` (and any other existing
// importer) can keep pulling this from the service module rather than reaching
// into `@/types/api-contract` directly.
export type { PendingInvitationResponse }

// #16460: matches the backend's own GET /sessions/{id}/events default (api/collaboration_events.py).
const DEFAULT_SESSION_EVENTS_LIMIT = 50

// Session collaboration response types
export interface ParticipantResponse {
  user_id: string
  permission: string
  is_owner: boolean
  online?: boolean
}

export interface SessionParticipantsResponse {
  session_id: string
  owner_id: string
  participants: ParticipantResponse[]
  total_count: number
}

// #16460: SessionPresenceResponse, CollabEventResponse, SessionEventsResponse,
// PendingInvitationResponse, MyInvitationsResponse and InvitationRespondResponse
// are aliased from the generated contract in @/types/api-contract (imported
// above) rather than hand-typed here -- same approach already used for
// SessionInviteResponse/SessionRemoveResponse/SessionShareSecretResponse.

class ApiService {
  private client: typeof apiClient

  constructor() {
    this.client = apiClient
  }

  // Core HTTP methods - ApiClient already returns parsed JSON
  async get<T>(endpoint: string, options?: RequestOptions & { params?: Record<string, unknown> }): Promise<T> {
    let url = endpoint
    if (options?.params) {
      const searchParams = new URLSearchParams()
      for (const [key, value] of Object.entries(options.params)) {
        if (value !== undefined && value !== null) {
          searchParams.append(key, String(value))
        }
      }
      const queryString = searchParams.toString()
      if (queryString) {
        url = `${endpoint}${endpoint.includes('?') ? '&' : '?'}${queryString}`
      }
    }
    return await this.client.get(url, options) as T
  }

  async post<T>(endpoint: string, data: unknown, options?: RequestOptions & { params?: Record<string, unknown> }): Promise<T> {
    let url = endpoint
    if (options?.params) {
      const searchParams = new URLSearchParams()
      for (const [key, value] of Object.entries(options.params)) {
        if (value !== undefined && value !== null) {
          searchParams.append(key, String(value))
        }
      }
      const queryString = searchParams.toString()
      if (queryString) {
        url = `${endpoint}${endpoint.includes('?') ? '&' : '?'}${queryString}`
      }
    }
    return await this.client.post(url, data, options) as T
  }

  async put<T>(endpoint: string, data: unknown): Promise<T> {
    return await this.client.put(endpoint, data) as T
  }

  async delete<T>(endpoint: string): Promise<T> {
    return await this.client.delete(endpoint) as T
  }

  // Chat API
  async sendMessage(message: string, options: Record<string, unknown> = {}): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/chats/` + (options.chatId || 'default') + '/message', {
      message,
      ...options
    })
  }

  async getChatHistory(): Promise<ApiResponse<ChatMessage[]>> {
    return this.get(`${getApiBase()}/chat/sessions`)
  }

  async getChatSessions(): Promise<ApiResponse<ChatSession[]>> {
    return this.get(`${getApiBase()}/chat/sessions`)
  }

  async getChatMessages(chatId: string): Promise<ApiResponse<{ history: ChatMessage[] }>> {
    return this.get(`${getApiBase()}/chat/sessions/${chatId}`)
  }

  async deleteChatHistory(chatId: string): Promise<ApiResponse> {
    return this.delete(`${getApiBase()}/chats/${chatId}`)
  }

  // Session Collaboration API (Issue #3986; #16443 added the remaining
  // api/collaboration.py endpoints -- invite/remove/share/presence)
  async getSessionParticipants(sessionId: string): Promise<SessionParticipantsResponse> {
    return this.get<SessionParticipantsResponse>(`${getApiBase()}/sessions/${sessionId}/participants`)
  }

  async inviteToSession(
    sessionId: string,
    userId: string,
    permission: 'editor' | 'viewer'
  ): Promise<SessionInviteResponse> {
    return this.post<SessionInviteResponse>(`${getApiBase()}/sessions/${sessionId}/invite`, {
      user_id: userId,
      permission
    })
  }

  async removeFromSession(sessionId: string, userId: string): Promise<SessionRemoveResponse> {
    return this.post<SessionRemoveResponse>(`${getApiBase()}/sessions/${sessionId}/remove`, {
      user_id: userId
    })
  }

  async shareSecretWithSession(
    sessionId: string,
    secretId: string,
    participantIds?: string[]
  ): Promise<SessionShareSecretResponse> {
    return this.post<SessionShareSecretResponse>(`${getApiBase()}/sessions/${sessionId}/secrets/share`, {
      secret_id: secretId,
      participant_ids: participantIds ?? null
    })
  }

  async getSessionPresence(sessionId: string): Promise<SessionPresenceResponse> {
    return this.get<SessionPresenceResponse>(`${getApiBase()}/sessions/${sessionId}/presence`)
  }

  async getSessionEvents(
    sessionId: string,
    limit: number = DEFAULT_SESSION_EVENTS_LIMIT,
    before?: string
  ): Promise<SessionEventsResponse> {
    return this.get<SessionEventsResponse>(`${getApiBase()}/sessions/${sessionId}/events`, {
      params: { limit, before }
    })
  }

  async getMyInvitations(): Promise<MyInvitationsResponse> {
    return this.get<MyInvitationsResponse>(`${getApiBase()}/sessions/invitations/mine`)
  }

  async respondToInvitation(sessionId: string, accept: boolean): Promise<InvitationRespondResponse> {
    return this.post<InvitationRespondResponse>(`${getApiBase()}/sessions/${sessionId}/invitations/respond`, {
      accept
    })
  }

  // Workflow API
  // #23002: the legacy /workflow/workflow/* routes read a dict nothing writes;
  // the manager-backed reads and controls live under /workflow-automation.
  async getWorkflows(): Promise<ApiResponse> {
    return (await apiClient.call('get', '/api/workflow-automation/active_workflows')) as ApiResponse
  }

  async getWorkflowDetails(workflowId: string): Promise<ApiResponse> {
    return (await apiClient.call('get', '/api/workflow-automation/workflow_status/{workflow_id}', {
      path: { workflow_id: workflowId }
    })) as ApiResponse
  }

  async getWorkflowStatus(workflowId: string): Promise<ApiResponse> {
    return (await apiClient.call('get', '/api/workflow-automation/workflow_progress/{workflow_id}', {
      path: { workflow_id: workflowId }
    })) as ApiResponse
  }

  async approveWorkflowStep(workflowId: string, approval: WorkflowApproval): Promise<ApiResponse> {
    // control_workflow supports pause/resume/cancel/approve_step/skip_step and has no
    // reject action or comment field; sending a denial as approve_step would approve it.
    if (!approval.approved) {
      throw new Error('Rejecting a workflow step is not supported by /workflow-automation/control_workflow')
    }
    return (await apiClient.call('post', '/api/workflow-automation/control_workflow', {
      body: { workflow_id: workflowId, action: 'approve_step', step_id: approval.stepId }
    })) as ApiResponse
  }

  async executeWorkflow(request: { message: string; [key: string]: unknown }): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/workflow/execute`, request)
  }

  async cancelWorkflow(workflowId: string): Promise<ApiResponse> {
    return (await apiClient.call('post', '/api/workflow-automation/control_workflow', {
      body: { workflow_id: workflowId, action: 'cancel' }
    })) as ApiResponse
  }

  async getPendingApprovals(workflowId: string): Promise<ApiResponse> {
    return (await apiClient.call('get', '/api/workflow-automation/step_approvals/{workflow_id}', {
      path: { workflow_id: workflowId }
    })) as ApiResponse
  }

  // Research Agent API
  // #12326: backend serves this at POST /api/agent/research/comprehensive
  // (autobot-backend/api/agent.py:1126). The bare /research/comprehensive path 404'd.
  // Body maps to ResearchTaskRequest (autobot-backend/api/schemas_agent.py:1625):
  // required field is `research_query`; the backend has no `focus`/`max_results`
  // concept, so those legacy args are ignored. `include_web`/`include_code_search`
  // default server-side (True/False).
  async performResearch(query: string): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/agent/research/comprehensive`, {
      research_query: query
    })
  }

  async researchTools(query: string): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/ai-stack/research/web`, {
      query,
      focus: 'installation_usage'
    })
  }

  async getInstallationGuide(toolName: string): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/ai-stack/research/comprehensive`, {
      query: `installation guide for ${toolName}`,
      focus: 'installation'
    })
  }

  // Settings API: getSettings/updateSettings/saveSettings removed for #16465
  // -- zero real callers (only the now-removed useSettingsApi and this
  // file's own integration test referenced them). Superseded by
  // utils/ApiClient.ts's getSettings()/saveSettings(), already live via
  // AgentSettingsPanel.vue and BatchApiService.ts.

  // System API
  async getSystemStatus(): Promise<ApiResponse> {
    return this.get(`${getApiBase()}/system/info`)
  }

  async getSystemHealth(): Promise<ApiResponse> {
    return this.get(`${getApiBase()}/health`)
  }

  async getSystemInfo(): Promise<ApiResponse> {
    return this.get(`${getApiBase()}/system/info`)
  }

  // Terminal API
  async executeCommand(command: string, options: Record<string, unknown> = {}): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/agent-terminal/execute`, { command, ...options })
  }

  async interruptProcess(): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/agent-terminal/execute`, { interrupt: true })
  }

  async killAllProcesses(): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/agent-terminal/execute`, { kill: true })
  }

  // Knowledge Base API
  async searchKnowledge(query: string, limit = 5): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/chat-knowledge/search`, {
      query,
      n_results: limit
    })
  }

  async searchKnowledgeBase(query: string, limit = 5): Promise<ApiResponse> {
    return this.searchKnowledge(query, limit)
  }

  async addKnowledge(content: string, metadata: Record<string, unknown> = {}): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/chat-knowledge/knowledge/add_temporary`, {
      content,
      metadata
    })
  }

  async getChatKnowledgeContext(chatId: string): Promise<ApiResponse> {
    return this.get(`${getApiBase()}/chat-knowledge/context/${chatId}`)
  }

  async associateFileWithChat(data: {
    chat_id: string;
    file_path: string;
    association_type: string;
    metadata?: Record<string, unknown>;
  }): Promise<ApiResponse> {
    return this.post(`${getApiBase()}/chat-knowledge/files/associate`, data)
  }

  async getKnowledgeBaseStats(): Promise<ApiResponse> {
    return this.get(`${getApiBase()}/knowledge_base/stats/basic`)
  }

  // Monitoring & Health
  async getServiceHealth(): Promise<ApiResponse> {
    try {
      const response = await this.get<ApiResponse>(`${getApiBase()}/monitoring/services/health`);
      return response;
    } catch (error: unknown) {
      const errorMessage = error instanceof Error ? error.message : String(error);
      logger.warn('[ApiService] Service health check failed, using fallback:', errorMessage);
      return {
        success: false,
        error: errorMessage,
        data: {
          services: {
            backend: { status: 'warning', health: 'Status Unknown' },
            redis: { status: 'warning', health: 'Status Unknown' },
            ollama: { status: 'warning', health: 'Status Unknown' }
          }
        }
      } as ApiResponse;
    }
  }

  async getSystemMetrics(): Promise<ApiResponse> {
    return this.get(`${getApiBase()}/monitoring/hardware/system`)
  }
}

export const apiService = new ApiService()
export default apiService
