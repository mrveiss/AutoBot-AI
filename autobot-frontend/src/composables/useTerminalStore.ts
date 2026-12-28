// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import appConfig from '@/config/AppConfig.js'
import { useHostSelection } from '@/composables/useHostSelection'
import { createLogger } from '@/utils/debugUtils'
import apiClient from '@/utils/ApiClient'
import { getApiBase } from '@/config/ssot-config'

// Create scoped logger for TerminalStore
const logger = createLogger('TerminalStore')

// Host configuration interface
export interface HostConfig {
  id: string
  name: string
  ip: string
  port: number
  description: string
}

// Terminal session state interface
export interface TerminalSession {
  id: string
  host: HostConfig
  status: 'disconnected' | 'connecting' | 'connected' | 'ready' | 'error' | 'reconnecting'
  controlState: 'user' | 'agent'
  createdAt: Date
  lastActivityAt: Date
}

// Terminal tab configuration
export interface TerminalTab {
  id: string
  name: string
  sessionId: string
  host: HostConfig
  isActive: boolean
}

// #16258: no built-in hosts, so no server address is compiled into the web client. The list is
// the hosts the signed-in user may see, from GET /api/infrastructure/hosts.
export let AVAILABLE_HOSTS: HostConfig[] = []

export function getAvailableHosts(): HostConfig[] {
  return AVAILABLE_HOSTS
}

// A person who may not list hosts, or is signed out, gets an empty list.
export async function loadAvailableHosts(): Promise<void> {
  const { loadTerminalHosts } = useHostSelection()
  AVAILABLE_HOSTS = [...(await loadTerminalHosts())]
}

export const useTerminalStore = defineStore('terminal', () => {
  // State
  const sessions = ref<Map<string, TerminalSession>>(new Map())
  const activeSessionId = ref<string | null>(null)
  const selectedHost = ref<HostConfig | null>(getAvailableHosts()[0] ?? null)
  const terminalTabs = ref<TerminalTab[]>([])
  const commandHistory = ref<Map<string, string[]>>(new Map()) // host.id -> commands[]
  const agentControlEnabled = ref<boolean>(false)

  loadAvailableHosts()
    .then(() => {
      // The selection is stored in the browser: one that is no longer in the list is dropped.
      const hosts = getAvailableHosts()
      selectedHost.value = hosts.find(host => host.id === selectedHost.value?.id) ?? hosts[0] ?? null
    })
    .catch((error: unknown) => logger.warn('Failed to load terminal hosts:', error))

  // Computed
  const activeSession = computed(() => {
    return activeSessionId.value ? getSession(activeSessionId.value) : null
  })

  const activeTabs = computed(() => {
    return terminalTabs.value.filter(tab => tab.isActive)
  })

  const connectedSessions = computed(() => {
    return Array.from(sessions.value.values()).filter(
      session => session.status === 'connected' || session.status === 'ready'
    )
  })

  // Actions
  const createSession = (sessionId: string, host: HostConfig): TerminalSession => {
    const session: TerminalSession = {
      id: sessionId,
      host,
      status: 'disconnected',
      controlState: 'agent',  // Default to agent control mode
      createdAt: new Date(),
      lastActivityAt: new Date()
    }

    sessions.value.set(sessionId, session)
    return session
  }

  const updateSessionStatus = (
    sessionId: string,
    status: TerminalSession['status']
  ): void => {
    const session = getSession(sessionId)
    if (session) {
      session.status = status
      session.lastActivityAt = new Date()
    }
  }

  const updateControlState = (
    sessionId: string,
    controlState: 'user' | 'agent'
  ): void => {
    const session = getSession(sessionId)
    if (session) {
      session.controlState = controlState
      session.lastActivityAt = new Date()
    }
  }

  const setActiveSession = (sessionId: string | null): void => {
    activeSessionId.value = sessionId
  }

  const removeSession = (sessionId: string): void => {
    // Ensure sessions.value is a Map (handles persistence/hydration issues)
    // Type-safe conversion: When Pinia persists/restores, Map becomes Record<string, TerminalSession>
    if (!(sessions.value instanceof Map)) {
      type SessionEntry = [string, TerminalSession]
      const plainObject: Record<string, TerminalSession> = sessions.value as unknown as Record<string, TerminalSession>
      const entries: SessionEntry[] = Object.entries(plainObject)
      sessions.value = new Map(entries)
    }

    sessions.value.delete(sessionId)
    if (activeSessionId.value === sessionId) {
      activeSessionId.value = null
    }
  }

  const setSelectedHost = (host: HostConfig): void => {
    selectedHost.value = host
  }

  const addCommandToHistory = (hostId: string, command: string): void => {
    if (!commandHistory.value.has(hostId)) {
      commandHistory.value.set(hostId, [])
    }

    const history = commandHistory.value.get(hostId)!
    // Avoid duplicates
    if (history[history.length - 1] !== command) {
      history.push(command)
      // Limit history to last 100 commands
      if (history.length > 100) {
        history.shift()
      }
    }
  }

  const getCommandHistory = (hostId: string): string[] => {
    return commandHistory.value.get(hostId) || []
  }

  const clearCommandHistory = (hostId: string): void => {
    commandHistory.value.delete(hostId)
  }

  // Terminal tabs management
  const addTab = (tab: TerminalTab): void => {
    // Deactivate all tabs
    terminalTabs.value.forEach(t => (t.isActive = false))
    // Add new tab as active
    terminalTabs.value.push({ ...tab, isActive: true })
  }

  const removeTab = (tabId: string): void => {
    const index = terminalTabs.value.findIndex(tab => tab.id === tabId)
    if (index !== -1) {
      terminalTabs.value.splice(index, 1)
      // Activate previous tab if removed tab was active
      if (terminalTabs.value.length > 0 && index > 0) {
        terminalTabs.value[index - 1].isActive = true
      } else if (terminalTabs.value.length > 0) {
        terminalTabs.value[0].isActive = true
      }
    }
  }

  const setActiveTab = (tabId: string): void => {
    terminalTabs.value.forEach(tab => {
      tab.isActive = tab.id === tabId
    })
  }

  const renameTab = (tabId: string, newName: string): void => {
    const tab = terminalTabs.value.find(t => t.id === tabId)
    if (tab) {
      tab.name = newName
    }
  }

  // Get host by ID
  const getHostById = (hostId: string): HostConfig | undefined => {
    const hosts = getAvailableHosts()
    const found = hosts.find(host => host.id === hostId)
    if (!found) {
      logger.warn(`Host not found: ${hostId}, available hosts:`, hosts.map(h => h.id))
    }
    return found
  }

  // Get host by IP
  const getHostByIp = (ip: string): HostConfig | undefined => {
    return getAvailableHosts().find(host => host.ip === ip)
  }

  // Agent control management
  const enableAgentControl = (): void => {
    agentControlEnabled.value = true
  }

  const disableAgentControl = (): void => {
    agentControlEnabled.value = false
  }

  const requestUserTakeover = (sessionId: string): void => {
    updateControlState(sessionId, 'user')
    disableAgentControl()
  }

  const requestAgentControl = (sessionId: string): void => {
    updateControlState(sessionId, 'agent')
    enableAgentControl()
  }

  // Ensure sessions is a Map (handles persistence/hydration issues)
  // Type-safe conversion: When Pinia persists/restores, Map becomes Record<string, TerminalSession>
  const ensureSessionsMap = (): Map<string, TerminalSession> => {
    if (!(sessions.value instanceof Map)) {
      type SessionEntry = [string, TerminalSession]
      const plainObject: Record<string, TerminalSession> = sessions.value as unknown as Record<string, TerminalSession>
      const entries: SessionEntry[] = Object.entries(plainObject)
      sessions.value = new Map(entries)
    }
    return sessions.value
  }

  // Get session by ID with Map safety
  const getSession = (sessionId: string): TerminalSession | undefined => {
    return ensureSessionsMap().get(sessionId)
  }

  // Cleanup all sessions
  const cleanup = (): void => {
    ensureSessionsMap().clear()
    terminalTabs.value = []
    activeSessionId.value = null
  }

  /**
   * Fetch existing agent-terminal sessions for a given conversation ID.
   * Extracted from Terminal.vue (issue #6080) — previously inline fetchWithAuth GET.
   * Returns the sessions array from the backend response.
   */
  const fetchAgentTerminalSessions = async (conversationId: string): Promise<Record<string, unknown>[]> => {
    const sessionsUrl = await appConfig.getApiUrl(
      `${getApiBase()}/agent-terminal/sessions?conversation_id=${conversationId}`
    )
    const data = await apiClient.get<{ sessions?: Record<string, unknown>[] }>(sessionsUrl)
    return data.sessions ?? []
  }

  /**
   * Create a new agent-terminal session for a chat conversation.
   * Extracted from Terminal.vue (issue #6080) — previously inline fetchWithAuth POST.
   * Returns the newly-created session_id string.
   */
  const createAgentTerminalSession = async (params: {
    agent_id: string
    agent_role: string
    conversation_id: string
    host: string
    metadata: Record<string, unknown>
  }): Promise<string> => {
    const createUrl = await appConfig.getApiUrl(`${getApiBase()}/agent-terminal/sessions`)
    const data = await apiClient.post<{ session_id: string }>(createUrl, params)
    return data.session_id
  }

  return {
    // State
    sessions,
    activeSessionId,
    selectedHost,
    terminalTabs,
    commandHistory,
    agentControlEnabled,

    // Computed
    activeSession,
    activeTabs,
    connectedSessions,

    // Actions
    createSession,
    updateSessionStatus,
    updateControlState,
    setActiveSession,
    removeSession,
    getSession,
    setSelectedHost,
    addCommandToHistory,
    getCommandHistory,
    clearCommandHistory,
    addTab,
    removeTab,
    setActiveTab,
    renameTab,
    getHostById,
    getHostByIp,
    enableAgentControl,
    disableAgentControl,
    requestUserTakeover,
    requestAgentControl,
    cleanup,
    fetchAgentTerminalSessions,
    createAgentTerminalSession
  }
}, {
  persist: {
    key: 'autobot-terminal-store',
    storage: localStorage,
    paths: ['selectedHost'] // Only persist selectedHost (Map objects don't serialize to JSON correctly)
  }
})
