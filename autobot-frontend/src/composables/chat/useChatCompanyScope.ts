// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * useChatCompanyScope -- the chat list follows the active company (#21997).
 *
 * The backend returns the active company's chats plus the Unassigned ones (chats that carry no
 * company). This reloads the list in place when the top-bar company changes, closes an open chat
 * that belongs to another company, and assigns one Unassigned chat to a company on a person's
 * explicit request through the existing ApiClient.assignChatCompany. Nothing is ever assigned
 * automatically.
 */
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useChatStore } from '@/stores/useChatStore'
import { useChatController } from '@/models/controllers'
import { useLlcCompanyStore } from '@/stores/useLlcCompanyStore'
import { useNotificationBus } from '@/composables/useNotificationBus'
import { chatRepository } from '@/models/repositories'
import { getSelectedCompanyId } from '@/utils/orgContext'
import { getAuthToken } from '@/utils/fetchWithAuth'
import { useUserStore } from '@/stores/useUserStore'
import ApiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useChatCompanyScope')

/**
 * The one rule (#23167): the open chat stays only when the company-scoped list shows it (its own company or
 * Unassigned). Applied on a company change and on the initial load, which restores a chat id from localStorage.
 */
export function closeChatOutsideScope(
  store: { currentSessionId: string | null },
  isShown: (id: string) => boolean,
): void {
  if (store.currentSessionId && !isShown(store.currentSessionId)) store.currentSessionId = null
}

/**
 * Initial load: drop a restored chat the company-scoped list does not hold. The list is fetched here with the
 * company named, so it is merged with the Unassigned chats (fetchChatList) and never an unscoped batch list.
 * No active company, no restored chat, no token or a failed fetch closes nothing.
 */
export async function closeRestoredOtherCompanyChat(): Promise<void> {
  const store = useChatStore()
  const companyId = getSelectedCompanyId()
  const restored = store.currentSessionId
  if (!restored || !companyId || !getAuthToken()) return // before login there is nothing to fetch or close
  try {
    const ids = new Set((await chatRepository.getChatList(companyId)).map((s) => s.id))
    // The user may have opened another chat or switched company while the list was in flight: leave that alone.
    if (store.currentSessionId !== restored || getSelectedCompanyId() !== companyId) return
    closeChatOutsideScope(store, (id) => ids.has(id))
  } catch (error) {
    logger.warn('Could not list the company chats; the restored chat stays open:', error)
  }
}

/**
 * Run the restored-chat close once per app load, for every route (#23167): App.vue calls this, and it is mounted on
 * routes that never mount ChatInterface (e.g. the Company OS CEO chat). It waits for authentication, so no
 * request goes out before login.
 */
export function useRestoredChatCloseOnce(): void {
  const user = useUserStore()
  let done = false
  watch(() => user.isAuthenticated, (ok) => {
    if (!ok || done) return
    done = true
    void closeRestoredOtherCompanyChat()
  }, { immediate: true })
}

export function useChatCompanyScope() {
  const { t } = useI18n()
  const store = useChatStore()
  const controller = useChatController()
  const companyStore = useLlcCompanyStore()
  const { showToast } = useNotificationBus()

  /** An Unassigned chat is visible in every company, so the one that was open stays open. */
  function isUnassigned(id: string): boolean {
    return store.sessions.some((s) => s.id === id && s.unassigned)
  }

  /** Close the open chat unless it is Unassigned, then reload; the reload reopens only a chat the new list still has. */
  async function reloadForCompany(): Promise<void> {
    closeChatOutsideScope(store, isUnassigned)
    await controller.loadChatSessions(true)
  }

  // The assignment picker needs the companies even when the chat is opened before any Company OS page.
  if (!companyStore.hasCompanies) void companyStore.fetchCompanies()

  watch(() => companyStore.selectedCompanyId, (next, prev) => {
    if (next !== prev) void reloadForCompany()
  })

  async function assignToCompany(sessionId: string, companyId: string): Promise<boolean> {
    try {
      await ApiClient.assignChatCompany(sessionId, companyId)
    } catch (error) {
      logger.error('Failed to assign chat to a company:', error)
      showToast(t('chat.sidebar.assignFailed'), 'error')
      return false
    }
    const name = companyStore.companies.find((c) => c.id === companyId)?.name ?? ''
    showToast(t('chat.sidebar.assignedSuccess', { company: name }), 'success')
    await controller.loadChatSessions(true) // assigning X while viewing Y keeps Y open
    return true
  }

  const companies = computed(() => companyStore.companies)
  return { companies, assignToCompany, reloadForCompany }
}
