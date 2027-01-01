// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #20976: the assign-bundle dialog takes its choices from GET /api/voice/bundles.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { defineComponent } from 'vue'
import en from '@/i18n/locales/en.json'

const rawRequest = vi.fn()

vi.mock('@/utils/ApiClient', () => ({ default: { rawRequest: (...args: unknown[]) => rawRequest(...args) } }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ isAdmin: false, currentUser: null }) }))
vi.mock('@/components/admin/AdminStatusControl.vue', () => ({ default: defineComponent({ template: '<span />' }) }))
vi.mock('@/components/admin/UserRoleSelect.vue', () => ({ default: defineComponent({ template: '<span />' }) }))
vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  BaseModal: defineComponent({
    props: { modelValue: Boolean },
    template: '<div v-if="modelValue"><slot /><slot name="actions" /></div>',
  }),
  BaseButton: defineComponent({ template: '<button><slot /></button>' }),
}))

import AdminUsersView from '../AdminUsersView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const alice = {
  id: 'u1',
  username: 'alice',
  email: 'alice@example.test',
  display_name: null,
  is_active: true,
  is_platform_admin: false,
  roles: [],
}
const bundles = [
  { name: 'voice_extended', label: 'Voice Extended', description: '', tool_count: 7 },
  { name: 'voice_new', label: 'Server Label', description: '', tool_count: 2 },
]

const ok = (data: unknown) => ({ ok: true, status: 200, json: async () => data })

function answer(bundleAnswer: unknown) {
  rawRequest.mockImplementation(async (url: string) => {
    if (url === '/api/voice/bundles') return bundleAnswer
    if (url.startsWith('/api/admin/voice/bundle/')) return ok({ user_id: 'u1', bundle_name: null })
    return ok({ users: [alice], total: 1 })
  })
}

async function openDialog(): Promise<VueWrapper> {
  const wrapper = mount(AdminUsersView, { global: { plugins: [i18n], stubs: { Icon: true } } })
  await flushPromises()
  await wrapper.get(`button[title="${en.adminUsers.titleAssignBundle}"]`).trigger('click')
  await flushPromises()
  return wrapper
}

describe('AdminUsersView voice bundle dialog (#20976)', () => {
  beforeEach(() => vi.clearAllMocks())

  it('lists what GET /api/voice/bundles returns', async () => {
    answer(ok(bundles))
    const wrapper = await openDialog()

    expect(rawRequest).toHaveBeenCalledWith('/api/voice/bundles')
    expect(wrapper.findAll('option').map((option) => option.text())).toEqual([
      en.adminUsers.useRoleDefault,
      'Voice Extended (up to 7 tools)',
      'Server Label (up to 2 tools)',
    ])
  })

  it('says so when the list cannot be loaded, and does not offer to save', async () => {
    answer({ ok: false, status: 500, json: async () => ({}) })
    const wrapper = await openDialog()

    expect(wrapper.text()).toContain(en.voiceBundle.listFailed)
    const save = wrapper.findAll('button').find((button) => button.text() === en.common.save)
    expect(save?.attributes('disabled')).toBeDefined()
  })
})
