// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** ProjectionRepairManager (#24338): starts the rebuild and shows what it could and could not restore. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import ProjectionRepairManager from '../ProjectionRepairManager.vue'
import apiClient from '@/utils/ApiClient'

vi.mock('@/utils/ApiClient', () => ({ default: { call: vi.fn() } }))

const confirm = vi.fn()
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm }) }))

const REPORT = { status: 'success', rebuilt: 1, failed: 0, counters: 'consistent', not_rebuilt: [] }

async function started() {
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const wrapper = mount(ProjectionRepairManager, { global: { plugins: [i18n] } })
  await wrapper.find('[data-testid="projection-repair-start"]').trigger('click')
  await flushPromises()
  return wrapper
}

describe('ProjectionRepairManager', () => {
  beforeEach(() => vi.clearAllMocks())

  it('calls the rebuild route and says what it restored and what it cannot', async () => {
    vi.mocked(apiClient.call).mockResolvedValue({
      status: 'success', rebuilt: 12, failed: 0, counters: 'corrected', not_rebuilt: ['category_membership']
    })

    const report = (await started()).find('[data-testid="projection-repair-report"]').text()

    expect(apiClient.call).toHaveBeenCalledWith('post', '/api/knowledge-maintenance/rebuild-projections')
    expect(report).toContain('Facts processed: 12')
    expect(report).toContain(en.knowledge.projectionRepair.counters.corrected)
    expect(report).toContain(en.knowledge.projectionRepair.kinds.category_membership)
  })

  it('says that a rebuild is already running', async () => {
    vi.mocked(apiClient.call).mockRejectedValue(new HttpError(409, 'A rebuild is already running'))

    const wrapper = await started()

    expect(wrapper.find('[data-testid="projection-repair-busy"]').text()).toBe(en.knowledge.projectionRepair.alreadyRunning)
    expect(wrapper.find('[data-testid="projection-repair-error"]').exists()).toBe(false)
  })

  it('says that the rebuild did not run', async () => {
    vi.mocked(apiClient.call).mockRejectedValue(new Error('down'))

    const wrapper = await started()

    expect(wrapper.find('[data-testid="projection-repair-error"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="projection-repair-report"]').exists()).toBe(false)
  })

  it('asks before restoring facts Redis does not hold, and again when their number changed', async () => {
    vi.mocked(apiClient.call)
      .mockResolvedValueOnce({ ...REPORT, awaiting_confirmation: 3, awaiting_digest: 'first' })
      .mockResolvedValueOnce({ ...REPORT, awaiting_confirmation: 2, awaiting_digest: 'second' })
      .mockResolvedValueOnce({ ...REPORT, awaiting_confirmation: 0 })
    confirm.mockResolvedValue(true)

    await started()

    expect(confirm).toHaveBeenCalledTimes(2)
    const sent = vi.mocked(apiClient.call).mock.calls.slice(1).map((call) => call[2])
    expect(sent).toEqual([
      { body: { confirm_restore: 3, confirm_digest: 'first' } },
      { body: { confirm_restore: 2, confirm_digest: 'second' } }
    ])
  })

  it('says that the vector count was not checked', async () => {
    vi.mocked(apiClient.call).mockResolvedValue({ ...REPORT, vectors_checked: false, awaiting_confirmation: 0 })

    const report = (await started()).find('[data-testid="projection-repair-report"]').text()

    expect(report).toContain(en.knowledge.projectionRepair.vectorsNotChecked)
  })

  it('sends no confirmation when the administrator declines', async () => {
    vi.mocked(apiClient.call).mockResolvedValue({ ...REPORT, awaiting_confirmation: 3 })
    confirm.mockResolvedValue(false)

    const report = (await started()).find('[data-testid="projection-repair-report"]').text()

    expect(apiClient.call).toHaveBeenCalledTimes(1)
    expect(report).toContain('until you confirm them: 3')
  })
})
