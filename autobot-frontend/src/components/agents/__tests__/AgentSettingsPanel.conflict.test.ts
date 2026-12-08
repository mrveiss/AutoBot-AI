// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #18493: a save refused because someone else changed the settings shows a reload prompt,
// and the reload reads the current settings; any other failure keeps its own message.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const getSettings = vi.fn()
const saveSettings = vi.fn()
const reloadSettings = vi.fn()
vi.mock('@/utils/ApiClient', () => ({
  default: {
    getSettings: (...a: unknown[]) => getSettings(...a),
    saveSettings: (...a: unknown[]) => saveSettings(...a),
    reloadSettings: (...a: unknown[]) => reloadSettings(...a),
  },
}))

import AgentSettingsPanel from '../AgentSettingsPanel.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function mountAndEdit() {
  const wrapper = mount(AgentSettingsPanel, { global: { plugins: [i18n] } })
  await flushPromises()
  await wrapper.find('input[type="number"]').setValue(7)
  return wrapper
}

async function clickSave(wrapper: Awaited<ReturnType<typeof mountAndEdit>>) {
  await wrapper.findAll('button').find((b) => b.text() === en.agent.settings.save)!.trigger('click')
  await flushPromises()
}

describe('AgentSettingsPanel stale save', () => {
  beforeEach(() => {
    getSettings.mockReset().mockResolvedValue({})
    saveSettings.mockReset()
    reloadSettings.mockReset().mockResolvedValue({})
  })

  it('a 409 shows the reload prompt, and the button reloads the settings', async () => {
    saveSettings.mockRejectedValue(new HttpError(409, 'Conflict'))
    const wrapper = await mountAndEdit()
    await clickSave(wrapper)

    expect(wrapper.text()).toContain(en.agent.settings.conflict.message)
    const reload = wrapper.findAll('button').find((b) => b.text() === en.agent.settings.conflict.reload)!
    await reload.trigger('click')
    await flushPromises()

    expect(reloadSettings).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).not.toContain(en.agent.settings.conflict.message)
  })

  it('another failure shows its own message and no reload prompt', async () => {
    saveSettings.mockRejectedValue(new Error('boom'))
    const wrapper = await mountAndEdit()
    await clickSave(wrapper)

    expect(wrapper.text()).toContain('boom')
    expect(wrapper.text()).not.toContain(en.agent.settings.conflict.reload)
  })
})
