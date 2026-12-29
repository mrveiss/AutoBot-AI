// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Issue #24021 — a resync whose service gave no healthy answer ends as `not_confirmed`. The code is synced, so
 * the page reads the difference again instead of keeping the old one, and still shows what the job said.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { ref } from 'vue'
import en from '@/locales/en.json'
import type { ComponentSyncJobState, ComponentSyncJobStatus, FileDriftReport } from '@/composables/useCodeSync'

const error = ref<string | null>(null)
const fetchDrift = vi.fn<() => Promise<FileDriftReport>>()
let finalStatus: ComponentSyncJobState

vi.mock('@/composables/useCodeSource', () => ({
  useCodeSource: () => ({ codeSource: ref(null), fetchCodeSource: vi.fn(), removeCodeSource: vi.fn() }),
}))

vi.mock('@/composables/useCodeSync', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/composables/useCodeSync')>()
  const nothing = () => vi.fn().mockResolvedValue(null)
  const none = () => vi.fn().mockResolvedValue([])
  return {
    ...actual,
    useCodeSync: () => ({
      loading: ref(false),
      error,
      status: ref(null),
      pendingNodes: ref([]),
      schedules: ref([]),
      roles: ref([]),
      hasOutdatedNodes: ref(false),
      outdatedCount: ref(0),
      totalNodes: ref(0),
      latestVersion: ref(null),
      hasUpdate: ref(false),
      fullTreeDriftReport: ref(null),
      fullTreeDriftError: ref(null),
      fetchStatus: nothing(),
      fetchPendingNodes: nothing(),
      fetchSchedules: nothing(),
      fetchRoles: nothing(),
      fetchFullTreeDrift: nothing(),
      refreshVersion: nothing(),
      getUpdateAllStatus: nothing(),
      getJobStatus: nothing(),
      getRecentJobs: none(),
      // as the real one: every request clears the message first
      fetchDrift: () => {
        error.value = null
        return fetchDrift()
      },
      startResolveDriftAsync: () => Promise.resolve(job('queued')),
      getResolveDriftStatus: () => Promise.resolve(job(finalStatus)),
      clearError: () => {
        error.value = null
      },
      setError: (message: string) => {
        error.value = message
      },
    }),
  }
})

import CodeSyncView from './CodeSyncView.vue'

const MESSAGE = 'sample-service did not answer after its restart'
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

function job(status: ComponentSyncJobState): ComponentSyncJobStatus {
  return {
    job_id: 'job-1',
    component: 'autobot-slm-backend',
    status,
    success: false,
    message: MESSAGE,
    post_steps: [],
    deps_changed: false,
  }
}

function report(drifted: boolean): FileDriftReport {
  return {
    checked_at: '2026-01-01T00:00:00Z',
    source_dir: 'source',
    deployed_dir: 'deployed',
    drift_detected: drifted,
    drifted_files: drifted ? [{ path: 'old-file.py', status: 'modified' }] : [],
    total_compared: 7,
    untracked_files: [],
  }
}

async function resyncEndingAs(status: ComponentSyncJobState) {
  finalStatus = status
  const wrapper = mount(CodeSyncView, {
    global: { plugins: [i18n], stubs: { ScheduleModal: true, CodeSourceModal: true } },
  })
  await flushPromises()
  for (const label of ['advancedDiagnostics', 'checkDrift', 'resyncFromSource'] as const) {
    const button = wrapper.findAll('button').find((b) => b.text().includes(en.codeSyncView[label]))
    expect(button, label).toBeTruthy()
    await button!.trigger('click')
    await flushPromises()
  }
  await vi.advanceTimersByTimeAsync(1000) // the first poll
  await flushPromises()
  return wrapper
}

describe('CodeSyncView resync that is not confirmed (#24021)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    error.value = null
    fetchDrift.mockReset()
    fetchDrift.mockResolvedValueOnce(report(true)).mockResolvedValue(report(false))
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('reads the difference again and keeps the message of the job', async () => {
    const wrapper = await resyncEndingAs('not_confirmed')
    expect(fetchDrift).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).not.toContain('old-file.py')
    expect(wrapper.text()).toContain(MESSAGE)
    wrapper.unmount()
  })

  it('leaves the old difference on screen after a failure, where nothing is known to be synced', async () => {
    const wrapper = await resyncEndingAs('failed')
    expect(fetchDrift).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('old-file.py')
    expect(wrapper.text()).toContain(MESSAGE)
    wrapper.unmount()
  })
})
