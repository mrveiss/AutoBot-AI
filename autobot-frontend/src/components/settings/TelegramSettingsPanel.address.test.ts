// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #24134: webhook mode needs an address; without one Telegram delivers nothing, and nobody was told. */

import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import i18n from '@/i18n'
import en from '@/i18n/locales/en.json'

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))

vi.mock('@/plugins/api', () => ({ useApiClient: () => api }))

import TelegramSettingsPanel from './TelegramSettingsPanel.vue'

const missing = en.settings.telegramPanel.webhookMissing

async function saveWith(mode: 'webhook' | 'polling', address: string) {
  const wrapper = mount(TelegramSettingsPanel, { global: { plugins: [i18n] } })
  await flushPromises()
  await wrapper.find(`input[value="${mode}"]`).setValue(true)
  await wrapper.find('.token-input').setValue('new-token')
  if (mode === 'webhook') await wrapper.find('input[type="url"]').setValue(address)
  await wrapper.find('.panel-actions button').trigger('click')
  await flushPromises()
  return wrapper
}

describe('TelegramSettingsPanel webhook address (#24134)', () => {
  // The app's i18n starts with no messages (#12342); a unit test has no bootstrap that loads them.
  beforeAll(() => {
    i18n.global.setLocaleMessage('en', en as never)
    i18n.global.locale.value = 'en'
  })

  beforeEach(() => {
    api.get.mockResolvedValue({ status: 'configured', ingest_mode: 'polling', webhook_url: null })
    api.post.mockResolvedValue({ status: 'success' })
  })

  it('asks for the address instead of saving without it, until polling is chosen', async () => {
    const wrapper = await saveWith('webhook', '')
    expect(wrapper.get('[role="alert"]').text()).toContain(missing)
    expect(api.post).not.toHaveBeenCalled()

    await wrapper.find('input[value="polling"]').setValue(true)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })

  it('saves webhook mode with an address', async () => {
    const wrapper = await saveWith('webhook', 'https://bot.example.com/')
    expect(api.post).toHaveBeenCalledWith('/api/telegram/config', {
      bot_token: 'new-token',
      ingest_mode: 'webhook',
      webhook_url: 'https://bot.example.com/api/telegram/webhook',
    })
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })

  it('asks for no address in polling mode', async () => {
    await saveWith('polling', '')
    expect(api.post).toHaveBeenCalledWith('/api/telegram/config', { bot_token: 'new-token', ingest_mode: 'polling' })
  })
})
