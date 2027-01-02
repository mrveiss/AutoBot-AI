// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { defineComponent, h, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'

const call = vi.fn()
vi.mock('@/utils/ApiClient', () => ({ default: { call: (...a: unknown[]) => call(...a) } }))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (_key: string, p: { model: string; provider: string }) => `${p.model} (${p.provider})` }),
}))

import { useAvailableModels } from '../useAvailableModels'
import { useModelPicker } from '../useModelPicker'

function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

const payload = { models: [{ name: 'm1' }], providers_queried: ['ollama'], providers_errored: [] }

describe('useAvailableModels retry (#23175)', () => {
  beforeEach(() => {
    call.mockReset()
  })

  it('joins a fetch already in flight instead of issuing a second request', async () => {
    const d = deferred<typeof payload>()
    call.mockReturnValueOnce(d.promise)
    const m = useAvailableModels()
    const first = m.fetchModels()
    const second = m.fetchModels()
    expect(call).toHaveBeenCalledTimes(1)
    d.resolve(payload)
    await Promise.all([first, second])
    expect(m.modelNames.value).toEqual(['m1'])
  })

  it('keeps the error while a retry is in flight and clears it on success', async () => {
    call.mockRejectedValueOnce(new Error('Network Error'))
    const m = useAvailableModels()
    await m.fetchModels()
    expect(m.error.value).toBe('Network Error')
    const d = deferred<typeof payload>()
    call.mockReturnValueOnce(d.promise)
    const retry = m.fetchModels()
    expect(m.error.value).toBe('Network Error')
    d.resolve(payload)
    await retry
    expect(m.error.value).toBeNull()
  })

  it('issues a fresh request once the previous one has settled', async () => {
    call.mockRejectedValueOnce(new Error('down')).mockResolvedValueOnce(payload)
    const m = useAvailableModels()
    await m.fetchModels()
    await m.fetchModels()
    expect(call).toHaveBeenCalledTimes(2)
  })
  it('a joined fetch that fails settles both callers and keeps the error set', async () => {
    call.mockRejectedValueOnce(new Error('first'))
    const m = useAvailableModels()
    await m.fetchModels()
    const d = deferred<typeof payload>()
    call.mockReturnValueOnce(d.promise)
    const a = m.fetchModels()
    const b = m.fetchModels()
    expect(call).toHaveBeenCalledTimes(2)
    d.reject(new Error('second'))
    await Promise.all([a, b])
    expect(m.error.value).toBe('second')
  })
})

describe('useModelPicker names the provider of each model (#23844)', () => {
  const listed = [
    { name: 'llama3:8b', provider: 'ollama', available: true },
    { name: 'google/gemma-2-9b-it', provider: 'openrouter', available: true },
    { name: 'gpt-4', provider: 'openai', available: true },
    { name: 'gpt-4', provider: 'custom_openai', available: true },
  ]

  beforeEach(() => {
    call.mockReset()
    call.mockResolvedValue({ models: listed, providers_queried: [], providers_errored: [] })
  })

  async function pick(saved: string[]) {
    const selected = ref<string[]>(saved)
    let picker!: ReturnType<typeof useModelPicker>
    mount(
      defineComponent({
        setup() {
          picker = useModelPicker(selected)
          return () => h('div')
        },
      }),
    )
    await flushPromises()
    return { selected, picker }
  }

  it('seeds the selection with provider/model specs', async () => {
    const { selected } = await pick([])
    expect(selected.value).toContain('openrouter/google/gemma-2-9b-it')
    expect(selected.value).toContain('ollama/llama3:8b')
  })

  it('maps a saved bare name through the list and keeps an unlisted one as unavailable', async () => {
    const { selected, picker } = await pick(['llama3:8b', 'google/gemma-2-9b-it', 'gone:1b'])
    expect(selected.value).toEqual(['ollama/llama3:8b', 'openrouter/google/gemma-2-9b-it', 'gone:1b'])
    expect(picker.isUnavailable('gone:1b')).toBe(true)
    expect(picker.isUnavailable('ollama/llama3:8b')).toBe(false)
  })

  it('keeps a choice of a provider that is down, though another lists a model of that whole name', async () => {
    call.mockResolvedValue({ models: listed, providers_queried: ['openrouter'], providers_errored: ['google'] })
    const { selected } = await pick(['google/gemma-2-9b-it'])
    expect(selected.value).toEqual(['google/gemma-2-9b-it'])
  })

  it('shows the provider only where two providers list the same name', async () => {
    const { picker } = await pick([])
    expect(picker.modelLabel('ollama/llama3:8b')).toBe('llama3:8b')
    expect(picker.modelLabel('openai/gpt-4')).toBe('gpt-4 (openai)')
  })
})
