// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #19706: an assigned node is offered for pairing, and only pressing Pair pairs it. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import NPUAssignedWorkersPanel from '../NPUAssignedWorkersPanel.vue'

const get = vi.fn()
const pairNPUWorker = vi.fn()

vi.mock('@/composables/useAutobotApi', () => ({
  useAutobotApi: () => ({ pairNPUWorker }),
  createAutobotBackendClient: () => ({ get }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })
const WORKER = { url: 'http://node:8081', hostname: 'npu-a' }

async function mounted() {
  const wrapper = mount(NPUAssignedWorkersPanel, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('NPUAssignedWorkersPanel', () => {
  beforeEach(() => {
    get.mockReset()
    pairNPUWorker.mockReset()
  })

  it('names the node and pairs nothing until asked', async () => {
    get.mockResolvedValue({ workers: [WORKER] })
    const wrapper = await mounted()
    expect(wrapper.text()).toContain('npu-a')
    expect(pairNPUWorker).not.toHaveBeenCalled()
  })

  it('pairs the node when Pair is pressed and tells the page', async () => {
    get.mockResolvedValueOnce({ workers: [WORKER] }).mockResolvedValueOnce({ workers: [] })
    pairNPUWorker.mockResolvedValue('paired; update the worker')
    const wrapper = await mounted()
    await wrapper.find('button').trigger('click')
    await flushPromises()
    expect(pairNPUWorker).toHaveBeenCalledWith({ url: WORKER.url, name: 'npu-a', enabled: true })
    expect(wrapper.emitted('paired')).toEqual([['paired; update the worker']])
    expect(wrapper.text()).not.toContain('npu-a')
  })

  it('says so when the assignments cannot be read', async () => {
    get.mockRejectedValue(new Error('down'))
    const wrapper = await mounted()
    expect(wrapper.text()).toContain('Could not read which nodes')
  })

  it('names the node and the backend\'s reason when pairing is refused, and keeps it listed (#23945)', async () => {
    get.mockResolvedValue({ workers: [WORKER] })
    pairNPUWorker.mockRejectedValue(new HttpError(400, 'Bad Request', { detail: 'the shared key is missing' }))
    const wrapper = await mounted()
    await wrapper.find('button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Could not pair the NPU worker on npu-a')
    expect(wrapper.text()).toContain('the shared key is missing')
    expect(wrapper.findAll('button')).toHaveLength(1)
    expect(wrapper.emitted('paired')).toBeUndefined()
  })
})
