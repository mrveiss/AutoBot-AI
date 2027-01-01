// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #20976 - the wake word section: it says that nothing listens yet, shows what is saved after every
 * answer rather than what was typed, and gives a readable sentence for each refusal.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseSwitch, HttpError } from '@autobot/ui'
import WakeWordSection from './WakeWordSection.vue'
import en from '@/locales/en.json'

const getWords = vi.fn()
const getConfig = vi.fn()
const addWord = vi.fn()
const removeWord = vi.fn()
const saveConfig = vi.fn()
const setEnabled = vi.fn()

vi.mock('@/composables/useWakeWordApi', () => ({
  useWakeWordApi: () => ({ getWords, getConfig, addWord, removeWord, saveConfig, setEnabled }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const CONFIG = { enabled: true, confidence_threshold: 0.7, cooldown_seconds: 2, max_cpu_percent: 15 }

async function mountSection() {
  const wrapper = mount(WakeWordSection, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

type Section = Awaited<ReturnType<typeof mountSection>>

const words = (wrapper: Section) => wrapper.findAll('[data-test="wake-word-item"] span').map((w) => w.text())
const numbers = (wrapper: Section) =>
  wrapper.findAll('input[type="number"]').map((i) => (i.element as HTMLInputElement).value)

async function add(wrapper: Section, word: string) {
  await wrapper.find('[data-test="wake-word-add"] input').setValue(word)
  await wrapper.find('[data-test="wake-word-add"]').trigger('submit')
  await flushPromises()
}

describe('WakeWordSection', () => {
  beforeEach(() => {
    getWords.mockReset().mockResolvedValue({ wake_words: ['hey autobot'], total: 1 })
    getConfig.mockReset().mockResolvedValue(CONFIG)
    addWord.mockReset().mockResolvedValue({ success: true, wake_words: ['hey autobot', 'computer'] })
    removeWord.mockReset().mockResolvedValue({ success: true, wake_words: [] })
    saveConfig.mockReset().mockResolvedValue({ ...CONFIG, confidence_threshold: 0.8 })
    setEnabled.mockReset().mockResolvedValue({ ...CONFIG, enabled: false })
  })

  it('shows what is saved, says nothing listens yet, and offers no CPU or listening setting', async () => {
    const wrapper = await mountSection()

    expect(words(wrapper)).toEqual(['hey autobot'])
    expect(numbers(wrapper)).toEqual(['0.7', '2'])
    expect(wrapper.text()).toContain('Nothing listens for the wake word yet')
    expect(wrapper.text()).not.toMatch(/CPU|listening/i)
  })

  it('shows the word as it was saved, not as it was typed', async () => {
    const wrapper = await mountSection()

    await add(wrapper, 'Computer!')

    expect(addWord).toHaveBeenCalledWith('Computer!')
    expect(words(wrapper)).toEqual(['hey autobot', 'computer'])
  })

  it('shows the threshold as it was saved after the answer', async () => {
    const wrapper = await mountSection()

    await wrapper.findAll('input[type="number"]')[0].setValue('0.80001')
    await wrapper.find('[data-test="wake-word-config"]').trigger('submit')
    await flushPromises()

    expect(saveConfig).toHaveBeenCalledWith({ confidence_threshold: 0.80001, cooldown_seconds: 2 })
    expect(numbers(wrapper)).toEqual(['0.8', '2'])
  })

  it('does not send a threshold outside 0 to 1', async () => {
    const wrapper = await mountSection()

    await wrapper.findAll('input[type="number"]')[0].setValue('5')

    expect(wrapper.find('[data-test="wake-word-save"]').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('from 0 to 1')
  })

  it('switches the installation off and shows the answer', async () => {
    const wrapper = await mountSection()

    await wrapper.find('[role="switch"]').trigger('click')
    await flushPromises()

    expect(setEnabled).toHaveBeenCalledWith(false)
    expect(wrapper.findComponent(BaseSwitch).props('modelValue')).toBe(false)
  })

  it.each([
    [400, 'At least one wake word must remain.'],
    [404, 'Reload the page'],
    [500, 'Could not save the change.'],
  ])('tells a refused removal with status %i in words', async (status, sentence) => {
    removeWord.mockRejectedValue(new HttpError(status, 'Error', { detail: 'raw server text' }))
    const wrapper = await mountSection()

    await wrapper.find('[data-test="wake-word-remove"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(sentence)
    expect(wrapper.text()).not.toContain('raw server text')
    expect(words(wrapper)).toEqual(['hey autobot'])
  })

  it("shows the server's own sentence when the account may not change it", async () => {
    setEnabled.mockRejectedValue(new HttpError(403, 'Forbidden', { detail: 'Ask an SLM administrator.' }))
    const wrapper = await mountSection()

    await wrapper.find('[role="switch"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Ask an SLM administrator.')
    expect(wrapper.findComponent(BaseSwitch).props('modelValue')).toBe(true)
  })

  it("shows the server's own sentence when a change cannot be made for now", async () => {
    const detail = 'The SLM has no signing secret to share with AutoBot'
    removeWord.mockRejectedValue(new HttpError(503, 'Unavailable', { detail }))
    const wrapper = await mountSection()

    await wrapper.find('[data-test="wake-word-remove"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(detail)
    expect(words(wrapper)).toEqual(['hey autobot'])
  })

  it('keeps its own sentence for a 503 that carries none', async () => {
    removeWord.mockRejectedValue(new HttpError(503, 'Unavailable'))
    const wrapper = await mountSection()

    await wrapper.find('[data-test="wake-word-remove"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('could not be read or saved')
  })

  it('says how long a word may be when one is refused', async () => {
    addWord.mockRejectedValue(new HttpError(400, 'Bad Request', { detail: 'raw server text' }))
    const wrapper = await mountSection()

    await add(wrapper, '?!')

    expect(wrapper.text()).toContain('2 to 50 characters')
  })

  it('offers to try again when the settings cannot be read', async () => {
    getConfig.mockRejectedValueOnce(new HttpError(503, 'Unavailable', { detail: 'raw server text' }))
    const wrapper = await mountSection()
    expect(wrapper.text()).toContain('could not be read or saved')

    await wrapper.find('[data-test="wake-word-retry"]').trigger('click')
    await flushPromises()

    expect(words(wrapper)).toEqual(['hey autobot'])
  })
})
