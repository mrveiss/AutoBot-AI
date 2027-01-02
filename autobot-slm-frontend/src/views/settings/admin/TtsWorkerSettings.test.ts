// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #23316 - the TTS worker settings page: the watermark checkbox loads the stored
 * value, Save sends it, Apply is refused while there are unsaved changes and
 * otherwise pushes to the nodes. Every string comes from en.json.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import TtsWorkerSettings from './TtsWorkerSettings.vue'
import en from '@/locales/en.json'

const getConfig = vi.fn()
const saveConfig = vi.fn()
const applyToNodes = vi.fn()

vi.mock('@/composables/useTtsWorkerConfigApi', () => ({
  useTtsWorkerConfigApi: () => ({ getConfig, saveConfig, applyToNodes }),
}))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function mountView() {
  const wrapper = mount(TtsWorkerSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('TtsWorkerSettings', () => {
  beforeEach(() => {
    getConfig.mockReset().mockResolvedValue({ config: { watermark_enabled: false } })
    saveConfig.mockReset().mockResolvedValue({ config: { watermark_enabled: true }, message: 'saved' })
    applyToNodes.mockReset().mockResolvedValue({ success: true, message: 'ok', node_count: 2 })
  })

  it('shows the stored switch and the localized label', async () => {
    getConfig.mockResolvedValue({ config: { watermark_enabled: true } })
    const wrapper = await mountView()

    expect((wrapper.find('[data-test="watermark"]').element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.text()).toContain('AI watermark on synthesized speech')
  })

  it('toggling then Save sends the new value', async () => {
    const wrapper = await mountView()

    await wrapper.find('[data-test="watermark"]').setValue(true)
    await wrapper.find('[data-test="save"]').trigger('click')
    await flushPromises()

    expect(saveConfig).toHaveBeenCalledWith({ watermark_enabled: true })
    expect(wrapper.text()).toContain('Configuration saved')
  })

  it('the switch is locked while Save is pending, so a later edit is never overwritten by the response', async () => {
    let finish: (value: unknown) => void = () => {}
    saveConfig.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const wrapper = await mountView()
    const box = () => wrapper.find('[data-test="watermark"]')

    await box().setValue(true)
    await wrapper.find('[data-test="save"]').trigger('click')
    expect(box().attributes('disabled')).toBeDefined()

    finish({ config: { watermark_enabled: true }, message: 'saved' })
    await flushPromises()
    expect(box().attributes('disabled')).toBeUndefined()
  })

  it('Apply is disabled while unsaved, then pushes to the nodes', async () => {
    const wrapper = await mountView()
    const apply = () => wrapper.find('[data-test="apply"]')

    await wrapper.find('[data-test="watermark"]').setValue(true)
    expect(apply().attributes('disabled')).toBeDefined()

    await wrapper.find('[data-test="save"]').trigger('click')
    await flushPromises()
    await apply().trigger('click')
    await flushPromises()

    expect(applyToNodes).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('Applied to 2 node(s)')
  })

  it('a failed Apply shows the backend message', async () => {
    applyToNodes.mockResolvedValue({ success: false, message: 'playbook failed', node_count: 1 })
    const wrapper = await mountView()

    await wrapper.find('[data-test="apply"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('playbook failed')
    expect(wrapper.text()).toContain('The switch stays as saved')
  })

  it('an Apply refused for an unpinned torch names the nodes and the way out, not success', async () => {
    const fatal = 'fatal: [n1]: FAILED! => {"msg": "TTS_TORCH_NOT_PINNED[n1] Nothing is installed"}'
    applyToNodes.mockResolvedValue({ success: false, message: '', node_count: 1, output: fatal })
    const wrapper = await mountView()

    await wrapper.find('[data-test="apply"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Apply failed on n1')
    expect(wrapper.text()).toContain('nothing was installed')
    expect(wrapper.text()).not.toContain('Applied to')
    expect(wrapper.text()).not.toContain('also failed on')
  })

  it('with several nodes a torch refusal also names those that failed for another reason', async () => {
    const output = [
      'fatal: [n1]: FAILED! => {"msg": "TTS_TORCH_NOT_PINNED[n1] Nothing is installed"}',
      'PLAY RECAP *****',
      'n1 : ok=3    changed=0    unreachable=0    failed=1    skipped=0',
      'n2 : ok=0    changed=0    unreachable=1    failed=0    skipped=0',
      'n3 : ok=9    changed=2    unreachable=0    failed=0    skipped=1',
    ].join('\n')
    applyToNodes.mockResolvedValue({ success: false, message: '', node_count: 3, output })
    const wrapper = await mountView()

    await wrapper.find('[data-test="apply"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Apply failed on n1:')
    expect(wrapper.text()).toContain('also failed on n2, for another reason')
    expect(wrapper.text()).not.toContain('n3')
  })

  it('a failed load disables every control, so Save cannot write off over a stored on, until Retry works', async () => {
    getConfig.mockRejectedValueOnce(new Error('boom'))
    const wrapper = await mountView()

    expect(wrapper.find('[data-test="watermark"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="save"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="apply"]').attributes('disabled')).toBeDefined()

    getConfig.mockResolvedValue({ config: { watermark_enabled: true } })
    await wrapper.find('[data-test="retry"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="watermark"]').attributes('disabled')).toBeUndefined()
    expect((wrapper.find('[data-test="watermark"]').element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.find('[data-test="retry"]').exists()).toBe(false)
  })

  it('clears the success timer on unmount', async () => {
    vi.useFakeTimers()
    const clear = vi.spyOn(globalThis, 'clearTimeout')
    const wrapper = await mountView()
    await wrapper.find('[data-test="watermark"]').setValue(true)
    await wrapper.find('[data-test="save"]').trigger('click')
    await flushPromises()

    wrapper.unmount()

    expect(clear).toHaveBeenCalled()
    vi.useRealTimers()
  })
})
