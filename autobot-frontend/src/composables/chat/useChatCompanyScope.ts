// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * useChatCompanyScope -- assigning a chat to a company on a person's explicit request (#21997).
 *
 * The personal /chat is never scoped to the top-bar company (#23167), so a company switch neither reloads nor
 * closes a /chat chat. An Unassigned chat is assigned through the existing ApiClient.assignChatCompany only when
 * asked; nothing is ever assigned automatically.
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useChatController } from '@/models/controllers'
import { useLlcCompanyStore } from '@/stores/useLlcCompanyStore'
import { useNotificationBus } from '@/composables/useNotificationBus'
import ApiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useChatCompanyScope')

export function useChatCompanyScope() {
  const { t } = useI18n()
  const controller = useChatController()
  const companyStore = useLlcCompanyStore()
  const { showToast } = useNotificationBus()

  // The assignment picker needs the companies even when the chat is opened before any Company OS page.
  if (!companyStore.hasCompanies) void companyStore.fetchCompanies()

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
  return { companies, assignToCompany }
}
