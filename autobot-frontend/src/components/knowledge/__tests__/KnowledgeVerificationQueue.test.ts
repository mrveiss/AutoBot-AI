// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The verification mode switch (#22021): one save at a time, and the switch stays usable by keyboard meanwhile.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { knowledgeRepository } from '@/models/repositories/KnowledgeRepository'
import type { VerificationConfig } from '@/types/knowledgeBase'
import KnowledgeVerificationQueue from '../KnowledgeVerificationQueue.vue'

vi.mock('@/models/repositories/KnowledgeRepository', () => ({
  knowledgeRepository: {
    getPendingVerifications: vi.fn(),
    getVerificationConfig: vi.fn(),
    updateVerificationConfig: vi.fn(),
  },
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const update = vi.mocked(knowledgeRepository.updateVerificationConfig)
const read = vi.mocked(knowledgeRepository.getVerificationConfig)
let pinia: Pinia

beforeEach(() => {
  document.body.innerHTML = ''
  update.mockReset()
  pinia = createPinia()
  setActivePinia(pinia)
  vi.mocked(knowledgeRepository.getPendingVerifications).mockResolvedValue({ sources: [], total: 0, page: 1 })
  read.mockReset().mockResolvedValue({ mode: 'autonomous', quality_threshold: 0.7 })
})

async function mountQueue() {
  const wrapper = mount(KnowledgeVerificationQueue, { attachTo: document.body, global: { plugins: [pinia, i18n] } })
  await flushPromises()
  const group = wrapper.get('[role="radiogroup"]')
  const option = (mode: string) => group.get<HTMLInputElement>(`input[value="${mode}"]`)
  return { wrapper, group, option }
}

describe('KnowledgeVerificationQueue mode switch', () => {
  it('saves one choice at a time, and shows the new one once the server has answered', async () => {
    let answer: (saved: { status: string; config: VerificationConfig }) => void = () => {}
    update.mockImplementation(() => new Promise((resolve) => { answer = resolve }))
    const { group, option } = await mountQueue()

    await option('collaborative').setValue(true)
    expect(group.attributes('aria-busy')).toBe('true')
    expect(option('collaborative').element.disabled).toBe(false)
    await flushPromises()
    await option('collaborative').setValue(true)
    await flushPromises()
    expect(update).toHaveBeenCalledTimes(1)
    expect(option('autonomous').element.checked).toBe(true)

    answer({ status: 'success', config: { mode: 'collaborative', quality_threshold: 0.7 } })
    await flushPromises()
    expect(option('collaborative').element.checked).toBe(true)
    expect(group.attributes('aria-busy')).toBe('false')
  })

  it('keeps the saved mode when the save fails, and can be tried again', async () => {
    update.mockRejectedValue(new Error('refused'))
    const { group, option } = await mountQueue()

    await option('collaborative').setValue(true)
    await flushPromises()
    expect(option('autonomous').element.checked).toBe(true)
    expect(group.attributes('aria-busy')).toBe('false')

    await option('collaborative').setValue(true)
    expect(update).toHaveBeenCalledTimes(2)
  })

  it('takes no choice and shows no setting until the first read has answered', async () => {
    let answer: (config: VerificationConfig) => void = () => {}
    read.mockImplementation(() => new Promise((resolve) => { answer = resolve }))
    const { wrapper, option } = await mountQueue()
    expect(option('autonomous').element.disabled).toBe(true)
    expect(option('autonomous').element.checked || option('collaborative').element.checked).toBe(false)
    expect(wrapper.get('.stats-bar').text()).not.toMatch(/\d\.\d/)

    answer({ mode: 'collaborative', quality_threshold: 0.9 })
    await flushPromises()
    expect(option('collaborative').element.disabled).toBe(false)
    expect(option('collaborative').element.checked).toBe(true)
    expect(wrapper.get('.stats-bar').text()).toContain('0.9')
  })

  it('reads the setting again before it saves a choice made after a failed read', async () => {
    read.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ mode: 'autonomous', quality_threshold: 0.95 })
    update.mockImplementation(async (config) => ({ status: 'success', config }))
    const { option } = await mountQueue()
    expect(option('autonomous').element.checked).toBe(false)

    await option('collaborative').setValue(true)
    await flushPromises()
    expect(update).toHaveBeenCalledExactlyOnceWith({ mode: 'collaborative', quality_threshold: 0.95 })
    expect(option('collaborative').element.checked).toBe(true)
  })

  it('saves nothing while the setting cannot be read', async () => {
    read.mockRejectedValue(new Error('offline'))
    const { group, option } = await mountQueue()

    await option('collaborative').setValue(true)
    await flushPromises()
    expect(update).not.toHaveBeenCalled()
    expect(option('collaborative').element.checked).toBe(false)
    expect(option('collaborative').element.disabled).toBe(false)
    expect(group.attributes('aria-busy')).toBe('false')
  })
})
