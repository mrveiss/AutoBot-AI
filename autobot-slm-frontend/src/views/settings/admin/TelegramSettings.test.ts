// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17813: the Telegram bot settings in the SLM, against the main backend's /telegram/config.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import { backendClient } from '@/testing/mockAutobotBackendClient'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

import TelegramSettings from './TelegramSettings.vue'

const L = en.settings.telegramBot
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const TYPED = 'x'.repeat(12)
let wrapper: VueWrapper

async function open() {
  wrapper = mount(TelegramSettings, { global: { plugins: [i18n] } })
  await flushPromises()
}
const at = (id: string) => wrapper.find(`[data-testid="${id}"]`)
async function save() {
  await wrapper.get('input[name="botToken"]').setValue(TYPED)
  await at('telegram-form').trigger('submit')
  await flushPromises()
}

describe('TelegramSettings (#17813)', () => {
  beforeEach(() => {
    backendClient.get.mockReset().mockResolvedValue({ status: 'not_configured', webhook_url: null })
    backendClient.post.mockReset().mockResolvedValue({ status: 'success', webhook_url: null, ingest_mode: 'polling' })
  })
  afterEach(() => wrapper.unmount())

  it('sends the token once in the chosen mode, then clears the field', async () => {
    await open()
    expect(backendClient.get).toHaveBeenCalledWith('/telegram/config')
    await wrapper.get('input[value="polling"]').setValue()
    await save()
    expect(backendClient.post).toHaveBeenCalledWith('/telegram/config', { bot_token: TYPED, ingest_mode: 'polling' })
    expect(wrapper.get<HTMLInputElement>('input[name="botToken"]').element.value).toBe('')
    expect(at('telegram-status').text()).toBe(L.statusConfigured)
  })

  it('adds the webhook path to the address typed', async () => {
    await open()
    await wrapper.get('input[name="webhookUrl"]').setValue('http://bot.example.test/')
    await save()
    expect(backendClient.post).toHaveBeenCalledWith('/telegram/config', {
      bot_token: TYPED,
      ingest_mode: 'webhook',
      webhook_url: 'http://bot.example.test/api/telegram/webhook',
    })
  })

  it('a state that cannot be read is an error, not "not configured"', async () => {
    backendClient.get.mockRejectedValue(HttpError.withDetail(503, 'Error', 'store unreadable'))
    await open()
    expect(at('telegram-load-failed').text()).toContain('store unreadable')
    expect(at('telegram-status').exists()).toBe(false)
  })

  it('shows why the server refused a token', async () => {
    backendClient.post.mockRejectedValue(HttpError.withDetail(400, 'Bad Request', 'Invalid Telegram bot token'))
    await open()
    await save()
    expect(at('telegram-save-failed').text()).toContain('Invalid Telegram bot token')
  })
})
