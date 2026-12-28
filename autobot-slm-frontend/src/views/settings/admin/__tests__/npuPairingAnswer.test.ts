// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** #23945: the NPU workers page shows what the backend answers to a pairing: its notice, or why it refused. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DOMWrapper, enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import NPUWorkersSettings from '../NPUWorkersSettings.vue'

const api = vi.hoisted(() => ({
  getNPUWorkers: vi.fn(),
  getNPULoadBalancingConfig: vi.fn(),
  pairNPUWorker: vi.fn(),
}))
const get = vi.hoisted(() => vi.fn())

vi.mock('@/composables/useAutobotApi', () => ({
  useAutobotApi: () => api,
  createAutobotBackendClient: () => ({ get }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })
const t = en.settings.admin.nPUWorkersSettings
const NOTICE = 'Successfully paired. This worker runs an older version: update the worker.'
const REASON = 'worker_url: Worker rejected pairing: the shared key is missing'
const body = new DOMWrapper(document.body)

async function mounted() {
  const wrapper = mount(NPUWorkersSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

/** Opens the dialog, fills the address and presses its Pair button. */
async function pairByAddress(wrapper: Awaited<ReturnType<typeof mounted>>) {
  await wrapper.findAll('button').find((b) => b.text() === t.pairWorker)!.trigger('click')
  const dialog = body.find('[role="dialog"]')
  await dialog.find('input[placeholder="10.0.0.22"]').setValue('192.0.2.8')
  await dialog.findAll('button').find((b) => b.text() === t.pairWorker)!.trigger('click')
  await flushPromises()
}

enableAutoUnmount(afterEach)

describe('the answer to pairing an NPU worker', () => {
  beforeEach(() => {
    api.getNPUWorkers.mockReset().mockResolvedValue([])
    api.getNPULoadBalancingConfig.mockReset().mockResolvedValue({})
    api.pairNPUWorker.mockReset()
    get.mockReset().mockResolvedValue({ workers: [] })
  })

  it('shows the notice of a worker paired by address, until it is dismissed', async () => {
    api.pairNPUWorker.mockResolvedValue(NOTICE)
    const wrapper = await mounted()
    await pairByAddress(wrapper)
    expect(body.find('[role="dialog"]').exists()).toBe(false)
    const alert = wrapper.findAll('[role="status"]').find((a) => a.text().includes(NOTICE))!
    await alert.find('button').trigger('click')
    expect(wrapper.text()).not.toContain(NOTICE)
  })

  it('keeps the notice of the first worker when a second one is paired', async () => {
    api.pairNPUWorker.mockResolvedValueOnce(NOTICE).mockResolvedValueOnce('Successfully paired with the second')
    const wrapper = await mounted()
    await pairByAddress(wrapper)
    await pairByAddress(wrapper)
    expect(wrapper.text()).toContain(NOTICE)
    expect(wrapper.text()).toContain('Successfully paired with the second')
  })

  it('cannot be closed while a pairing runs, so its refusal is not lost', async () => {
    let refuse: (reason: Error) => void = () => undefined
    api.pairNPUWorker.mockReturnValue(new Promise((_, reject) => { refuse = reject }))
    await pairByAddress(await mounted())
    const cancel = body.findAll('[role="dialog"] button').find((b) => b.text() === t.cancel)!
    expect(cancel.attributes('disabled')).toBeDefined()
    await body.find('.aui-dialog-overlay').trigger('click')
    refuse(new HttpError(400, 'Bad Request', { detail: REASON }))
    await flushPromises()
    expect(body.find('[role="dialog"] [role="alert"]').text()).toBe(REASON)
  })

  it('shows in the open dialog why a worker was refused', async () => {
    api.pairNPUWorker.mockRejectedValue(new HttpError(400, 'Bad Request', { detail: REASON }))
    await pairByAddress(await mounted())
    const alert = body.find('[role="dialog"] [role="alert"]')
    expect(alert.text()).toBe(REASON)
  })

  it('shows the notice of an assigned node paired from the list', async () => {
    get.mockResolvedValueOnce({ workers: [{ url: 'http://node:8081', hostname: 'npu-a' }] })
    api.pairNPUWorker.mockResolvedValue(NOTICE)
    const wrapper = await mounted()
    const row = wrapper.findAll('[role="status"]').find((a) => a.text().includes('npu-a'))!
    await row.find('button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(NOTICE)
  })
})
