// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24631: a stored read ends a scan's failure; "Refresh All" and the live timer read different things. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { ref } from 'vue'

const task = vi.hoisted(() => ({ error: null as unknown as { value: string | null } }))
const reads = vi.hoisted(() => ({ paths: [] as string[] }))

vi.mock('@/composables/useBackgroundTask', () => ({
  useBackgroundTask: () => {
    task.error = ref<string | null>(null)
    return {
      running: ref(false), error: task.error, result: ref(null), progress: ref(0),
      currentStep: ref(null), wasInterrupted: ref(false), taskStatus: ref(null),
      start: vi.fn(async () => false), reset: vi.fn(),
    }
  },
}))
vi.mock('@/composables/api/useFetchEndpoint', () => ({
  useFetchEndpoint: (cfg: { path: string }) => ({
    load: vi.fn(async () => { reads.paths.push(cfg.path) }),
    data: ref(null), error: ref(''), loading: ref(false), reset: vi.fn(),
  }),
}))

import { useTaskLoader } from '@/composables/useTaskLoader'
import { useDashboardLoaders } from '../useDashboardLoaders'

describe('a stored read after a failed scan (#24631)', () => {
  it('ends the failure once it puts a result in place', () => {
    const loader = useTaskLoader<{ n: number }>('/api/x')
    task.error.value = 'scan failed'
    loader.data.value = null
    expect(loader.error.value).toBe('scan failed')
    loader.data.value = { n: 1 }
    expect(loader.error.value).toBeNull()
  })
})

describe('Refresh All and the live timer (#24631)', () => {
  beforeEach(() => { vi.useFakeTimers(); reads.paths = [] })
  afterEach(() => { vi.useRealTimers() })

  const setup = () => {
    const stored = vi.fn(async () => {})
    const statistics = vi.fn(async () => {})
    const loaders = useDashboardLoaders({
      withSourceId: (u) => u,
      additionalRefreshCallbacks: () => [stored()],
      liveReads: () => [statistics()],
    })
    return { loaders, stored, statistics }
  }

  it('Refresh All runs the stored reads', async () => {
    const { loaders, stored } = setup()
    await loaders.refreshAllMetrics()
    expect(stored).toHaveBeenCalledTimes(1)
  })

  it('the timer reads the live cards and statistics only', async () => {
    const { loaders, stored, statistics } = setup()
    loaders.realTimeEnabled.value = true
    loaders.toggleRealTime()
    await vi.advanceTimersByTimeAsync(30000)
    expect(statistics).toHaveBeenCalledTimes(1)
    expect(reads.paths).toContain('/api/analytics/dashboard/overview')
    expect(stored).not.toHaveBeenCalled()
    loaders.realTimeEnabled.value = false
    loaders.toggleRealTime()
  })
})
