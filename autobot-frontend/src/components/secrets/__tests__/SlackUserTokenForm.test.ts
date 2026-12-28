// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * #23307: the Slack user token entry creates through the connector-bridged branch of POST /api/secrets/
 * (a per-token "slack:<uuid>" connector id, bearer credential), so the chat settings account picker can offer it.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import SlackUserTokenForm from '../SlackUserTokenForm.vue'

const createSecret = vi.fn()
vi.mock('@/utils/SecretsApiClient', () => ({
  secretsApiClient: { createSecret: (...args: unknown[]) => createSecret(...args) }
}))

const userStore = { isAdmin: true }
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => userStore }))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const TOKEN = 'xoxp-1-2-3'

function mountForm() {
  return mount(SlackUserTokenForm, { global: { plugins: [i18n] } })
}

beforeEach(() => {
  userStore.isAdmin = true
  createSecret.mockReset().mockResolvedValue({})
})

describe('SlackUserTokenForm', () => {
  it('sends the token as a bearer credential of the slack connector and announces the change', async () => {
    const wrapper = mountForm()
    await wrapper.find('[data-testid="slack-token-input"] input').setValue(TOKEN)
    await wrapper.find('[data-testid="slack-token-save"]').trigger('click')
    await flushPromises()
    const body = createSecret.mock.calls[0][0]
    expect(body).toMatchObject({ auth_type: 'BearerAuth', credentials: { token: TOKEN } })
    expect(body.connector_id).toMatch(/^slack:[0-9a-f-]{36}$/)
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })

  it('refuses a token that is not a Slack user token and never calls the API', async () => {
    const wrapper = mountForm()
    await wrapper.find('[data-testid="slack-token-input"] input').setValue('xoxb-bot-token')
    expect(wrapper.find('[data-testid="slack-token-save"]').attributes('disabled')).toBeDefined()
    expect(createSecret).not.toHaveBeenCalled()
  })

  it('shows a failure and keeps the entry for another try', async () => {
    createSecret.mockRejectedValueOnce(new Error('boom'))
    const wrapper = mountForm()
    await wrapper.find('[data-testid="slack-token-input"] input').setValue(TOKEN)
    await wrapper.find('[data-testid="slack-token-save"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(en.security.secretsManager.slackUserToken.failed)
    expect(wrapper.emitted('changed')).toBeUndefined()
  })

  it('gives every token its own connector id so no two share a stored name', async () => {
    const wrapper = mountForm()
    for (let i = 0; i < 2; i++) {
      await wrapper.find('[data-testid="slack-token-input"] input').setValue(TOKEN)
      await wrapper.find('[data-testid="slack-token-save"]').trigger('click')
      await flushPromises()
    }
    expect(createSecret.mock.calls[0][0].connector_id).not.toBe(createSecret.mock.calls[1][0].connector_id)
  })

  it('locks the entry while a save is pending, so a token typed meanwhile is never cleared unsaved', async () => {
    let finish: (value: unknown) => void = () => {}
    createSecret.mockReset().mockImplementation(() => new Promise((resolve) => { finish = resolve }))
    const wrapper = mountForm()
    await wrapper.find('[data-testid="slack-token-input"] input').setValue(TOKEN)
    await wrapper.find('[data-testid="slack-token-save"]').trigger('click')
    expect(wrapper.find('[data-testid="slack-token-input"] input').attributes('disabled')).toBeDefined()
    finish({})
    await flushPromises()
    expect(wrapper.find('[data-testid="slack-token-input"] input').attributes('disabled')).toBeUndefined()
    expect((wrapper.find('[data-testid="slack-token-input"] input').element as HTMLInputElement).value).toBe('')
  })

  it('shows a non-admin only an explanatory note, with no input', () => {
    userStore.isAdmin = false
    const wrapper = mountForm()
    expect(wrapper.find('[data-testid="slack-token-admin-note"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="slack-token-input"]').exists()).toBe(false)
  })

  it('still saves with a canonical v4 id where crypto.randomUUID is unavailable (plain-HTTP deployments)', async () => {
    vi.stubGlobal('crypto', { getRandomValues: globalThis.crypto.getRandomValues.bind(globalThis.crypto) })
    try {
      const wrapper = mountForm()
      await wrapper.find('[data-testid="slack-token-input"] input').setValue(TOKEN)
      await wrapper.find('[data-testid="slack-token-save"]').trigger('click')
      await flushPromises()
      expect(createSecret.mock.calls[0][0].connector_id).toMatch(
        /^slack:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
      )
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
