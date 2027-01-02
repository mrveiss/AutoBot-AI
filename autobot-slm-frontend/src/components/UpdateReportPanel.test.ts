// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23756: the panel shows what an update left undone, and never another run's report as this one's.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import type { UpdateAllJob } from '@/composables/useCodeSync'
import slmApiClient from '@/utils/ApiClient'
import UpdateReportPanel from './UpdateReportPanel.vue'

vi.mock('@/utils/ApiClient', () => ({ default: { get: vi.fn() } }))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const get = vi.mocked(slmApiClient.get)
const text = en.updateReportPanel
const WARNING = 'WARNING: optional media libraries were not installed on node'

function report(over: Record<string, unknown> = {}) {
  return {
    run_started_at: '2026-01-01T00:01:00.000000+00:00',
    log_present: true,
    log_unreadable: false,
    finished: true,
    failed_hosts: 0,
    unreachable_hosts: 0,
    failed_task: null,
    error: null,
    warnings: [] as string[],
    ...over,
  }
}

function job(selfUpdate = 'success', stageWarnings: string[] = []): UpdateAllJob {
  return {
    job_id: 'j1',
    status: 'completed',
    created_at: '2026-01-01T00:00:00+00:00',
    completed_at: '2026-01-01T00:10:00+00:00',
    stages: [
      { name: 'slm_self_update', status: selfUpdate },
      { name: 'fleet_nodes', status: 'success', warnings: stageWarnings },
    ],
  } as unknown as UpdateAllJob
}

async function shownFor(shownJob: UpdateAllJob | null) {
  const wrapper = mount(UpdateReportPanel, { props: { job: shownJob }, global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('UpdateReportPanel', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    get.mockReset()
  })
  afterEach(() => vi.useRealTimers())

  it('shows the warning of an update that succeeded', async () => {
    get.mockResolvedValue(report({ warnings: [WARNING] }))
    const wrapper = await shownFor(job())

    expect(wrapper.text()).toContain(text.succeeded)
    expect(wrapper.text()).toContain(WARNING)
    expect(get).toHaveBeenCalledWith('/code-sync/update-all/report')
  })

  it('shows the failed task and its error', async () => {
    get.mockResolvedValue(report({ failed_hosts: 1, failed_task: 'Install deps', error: 'no such package' }))
    const wrapper = await shownFor(job('failed'))

    expect(wrapper.text()).toContain('Install deps')
    expect(wrapper.text()).toContain('no such package')
    expect(wrapper.text()).not.toContain(text.succeeded)
  })

  it.each([
    ['there is no log', () => Promise.resolve(report({ log_present: false }))],
    ['the request fails', () => Promise.reject(new Error('502'))],
  ])('says the report could not be read when %s', async (_why, answer) => {
    get.mockImplementation(answer)
    const wrapper = await shownFor(job())

    expect(wrapper.text()).toContain(text.unreadable)
    expect(wrapper.text()).not.toContain(text.succeeded)
  })

  it('does not show the report of an older run as this one', async () => {
    get.mockResolvedValue(report({ run_started_at: '2025-12-31T00:00:00+00:00', warnings: [WARNING] }))
    const wrapper = await shownFor(job())

    expect(wrapper.text()).toContain('No report of this update was found')
    expect(wrapper.text()).not.toContain(WARNING)
    expect(wrapper.text()).not.toContain(text.succeeded)
  })

  it.each([
    ['the job has no end', { completed_at: null }, {}],
    ['the start does not read as a time', {}, { run_started_at: 'unknown' }],
  ])('shows no report as this update\'s when %s', async (_why, jobOver, reportOver) => {
    get.mockResolvedValue(report({ ...reportOver, warnings: [] }))
    const wrapper = await shownFor({ ...job(), ...jobOver } as UpdateAllJob)

    expect(wrapper.text()).toContain(text.unattributed)
    expect(wrapper.text()).not.toContain(text.succeeded)
  })

  it('keeps a later run\'s warnings apart from those of this Update All', async () => {
    get.mockResolvedValue(report({ run_started_at: '2026-01-01T00:20:00+00:00', warnings: ['WARNING: later'] }))
    const wrapper = await shownFor(job('success', [WARNING]))

    expect(wrapper.get('[data-testid="update-report-warnings"]').text()).toBe('WARNING: later')
    expect(wrapper.get('[data-testid="update-report-jobWarnings"]').text()).toBe(WARNING)
  })

  it('keeps the other nodes\' warnings when the SLM server was not updated', async () => {
    get.mockResolvedValue(report({ run_started_at: '2025-12-31T00:00:00+00:00' }))
    const wrapper = await shownFor(job('current', [WARNING]))

    expect(wrapper.text()).toContain(text.noOwnRun)
    expect(wrapper.text()).toContain(WARNING)
    expect(wrapper.text()).not.toContain(text.succeeded)
  })

  it('says nothing after an update that found the SLM server current and left nothing undone', async () => {
    get.mockResolvedValue(report({ run_started_at: '2025-12-31T00:00:00+00:00' }))
    const wrapper = await shownFor(job('current'))

    expect(wrapper.find('[data-testid="update-report"]').exists()).toBe(false)
  })

  it('without a job, tells what the last run left undone and says it is the last run', async () => {
    get.mockResolvedValue(report({ warnings: [WARNING] }))
    const wrapper = await shownFor(null)

    expect(wrapper.text()).toContain('last update run')
    expect(wrapper.text()).toContain(WARNING)
  })

  it('without a job, says nothing about a clean last run', async () => {
    get.mockResolvedValue(report())
    const wrapper = await shownFor(null)

    expect(wrapper.find('[data-testid="update-report"]').exists()).toBe(false)
  })
})
