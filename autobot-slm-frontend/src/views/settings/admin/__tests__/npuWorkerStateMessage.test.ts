// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** #24441: the list of NPU workers shows the server's message beside a worker's state. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import { toNPUWorker, type NPUWorker, type NPUWorkerDetails } from '@/composables/npuWorkerModel'
import NPUWorkersSettings from '../NPUWorkersSettings.vue'

const api = vi.hoisted(() => ({ getNPUWorkers: vi.fn(), getNPULoadBalancingConfig: vi.fn() }))

vi.mock('@/composables/useAutobotApi', () => ({
  useAutobotApi: () => api,
  createAutobotBackendClient: () => ({ get: vi.fn().mockResolvedValue({ workers: [] }) }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })

function row(status: NPUWorker['status'], message: string | null): NPUWorker {
  const details: NPUWorkerDetails = {
    config: {
      id: status,
      name: `worker-${status}`,
      url: 'http://worker:8081',
      platform: 'linux',
      enabled: true,
      priority: 1,
      weight: 1,
      max_concurrent_tasks: 4,
    },
    status: { status, current_load: 0, last_heartbeat: null, error_message: message },
  }
  return toNPUWorker(details)
}

async function rowsOf(workers: NPUWorker[]) {
  api.getNPUWorkers.mockResolvedValue(workers)
  const wrapper = mount(NPUWorkersSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper.findAll('tbody tr')
}

enableAutoUnmount(afterEach)

describe('the state message in the list of NPU workers', () => {
  beforeEach(() => {
    api.getNPUWorkers.mockReset()
    api.getNPULoadBalancingConfig.mockReset().mockResolvedValue({})
  })

  it.each([
    ['degraded', 'Pulse-probe: 3 consecutive failures (last: timeout)'],
    ['offline', 'Health check timeout'],
    ['online', 'Not probed: the worker reports no loaded model'],
  ] as const)('shows the message of a %s worker beside its state', async (status, message) => {
    const [line] = await rowsOf([row(status, message)])
    const cell = line.findAll('td')[1]
    expect(cell.text()).toContain(status)
    expect(cell.find('[data-testid="npu-state-message"]').text()).toBe(message)
  })

  it('keeps an unprobed healthy worker looking healthy, and a degraded one not', async () => {
    const [healthy, degraded] = await rowsOf([row('online', 'Not probed: x'), row('degraded', 'y')])
    expect(healthy.findAll('td')[1].find('span').classes()).toContain('bg-autobot-pill-ok-bg')
    expect(degraded.findAll('td')[1].find('span').classes()).toContain('bg-autobot-pill-warn-bg')
  })

  it('shows nothing where the server says nothing', async () => {
    const [line] = await rowsOf([row('online', null)])
    expect(line.find('[data-testid="npu-state-message"]').exists()).toBe(false)
  })
})
