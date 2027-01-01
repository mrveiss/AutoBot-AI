// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #17813: the preferences keep every per-user section after the installation-wide ones left for the admin console.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { shallowMount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { setActivePinia, createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Component } from 'vue'
import en from '@/i18n/locales/en.json'

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get: vi.fn().mockResolvedValue([]) }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), info: vi.fn(), warn: vi.fn(), debug: vi.fn() }),
}))

import { useUserStore, type UserProfile } from '@/stores/useUserStore'
import SettingsView from '../SettingsView.vue'
import ThemePresetPicker from '@/components/settings/ThemePresetPicker.vue'
import LanguageSettingsPanel from '@/components/settings/LanguageSettingsPanel.vue'
import VoiceSettingsPanel from '@/components/settings/VoiceSettingsPanel.vue'
import WebResearchStatus from '@/components/knowledge/WebResearchStatus.vue'
import ProviderAccountsSection from '@/components/settings/ProviderAccountsSection.vue'
import PresetsSettingsPanel from '@/components/settings/PresetsSettingsPanel.vue'
import PushNotificationSettingsPanel from '@/components/settings/PushNotificationSettingsPanel.vue'
import DeviceManagementPanel from '@/components/profile/DeviceManagementPanel.vue'
import TelemetrySettingsPanel from '@/components/settings/TelemetrySettingsPanel.vue'
import MemoryPrivacyPanel from '@/components/settings/MemoryPrivacyPanel.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const view = { render: () => null }
const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:any(.*)*', component: view }] })
const S = en.settings

const SECTIONS: Array<[string, Component[]]> = [
  [S.appearance, [ThemePresetPicker]],
  [S.language, [LanguageSettingsPanel]],
  [S.voice, [VoiceSettingsPanel]],
  [S.webResearch.title, [WebResearchStatus]],
  [S.apiKeys.stepKeys, [ProviderAccountsSection]],
  [S.presets.title, [PresetsSettingsPanel]],
  [S.notifications, [PushNotificationSettingsPanel]],
  [S.mobileDevices, [DeviceManagementPanel]],
  [S.privacy, [TelemetrySettingsPanel, MemoryPrivacyPanel]],
]

function preferences(role: UserProfile['role']) {
  const user = { id: 'u', username: 'u', displayName: 'U', role } as UserProfile
  useUserStore().login(user, { token: 't', expiresIn: 600 })
  return shallowMount(SettingsView, { global: { plugins: [i18n, router] } })
}

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
})

describe('the preferences after the split (#17813)', () => {
  it.each(SECTIONS)('an ordinary user reaches the %s section', async (label, panels) => {
    const wrapper = preferences('user')
    const tab = wrapper.findAll('.settings-tab').find((button) => button.text() === label)
    expect(tab, label).toBeDefined()
    await tab!.trigger('click')
    for (const panel of panels) expect(wrapper.findComponent(panel).exists()).toBe(true)
  })

  it.each(['user', 'admin'] as const)('the Connection section gives the %s the reachability test', async (role) => {
    const wrapper = preferences(role)
    await wrapper.findAll('.settings-tab').find((button) => button.text() === S.connection.title)!.trigger('click')
    expect(wrapper.find('[data-testid="test-backend-connection"]').exists()).toBe(true)
  })

  it.each(['user', 'admin'] as const)('the API Keys section gives the %s no key wizard', async (role) => {
    const wrapper = preferences(role)
    await wrapper.findAll('.settings-tab').find((button) => button.text() === S.apiKeys.stepKeys)!.trigger('click')
    // the panel stays: it holds the person's own provider accounts
    expect(wrapper.findComponent(ProviderAccountsSection).exists()).toBe(true)
    expect(wrapper.find('.open-wizard-btn').exists()).toBe(false)
  })

  it('offers even an administrator only these tabs: the installation-wide ones are in the admin console', () => {
    const tabs = preferences('admin').findAll('.settings-tab').map((button) => button.text())
    // the sections above, plus Connection: a tab added or brought back shows here
    expect(tabs).toHaveLength(SECTIONS.length + 1)
    expect(tabs).toContain(S.connection.title)
  })
})
