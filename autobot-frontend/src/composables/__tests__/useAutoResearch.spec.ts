// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi, beforeAll, beforeEach } from 'vitest'
import { HttpError } from '@autobot/ui'
import { loadLocaleMessages } from '@/i18n'
import en from '@/i18n/locales/en.json'
import { useAutoResearch } from '../useAutoResearch'

const mockGet = vi.fn()
const mockPost = vi.fn()
const mockCall = vi.fn()

/** The typed read of the pending autoresearch rows. */
const PENDING_READ = ['get', '/api/approval-gates/pending', { query: { source: 'autoresearch' } }] as const

// useAutoResearch was migrated from useApi → useApiClient (GH#7446).
// Mock the canonical surface so the stale vi.mock('../useApi') doesn't survive.
vi.mock('@/plugins/api', () => ({
  useApiClient: () => ({
    get: mockGet,
    post: mockPost,
    call: mockCall,
  }),
}))

// ApiClient.ts loads AppConfig which initialises ServiceDiscovery at module
// level. Stub the default export so that init chain never runs in tests.
vi.mock('@/utils/ApiClient', () => ({
  default: {
    get: mockGet,
    post: mockPost,
    checkHealth: vi.fn(),
    getConfiguration: vi.fn(() => ({ baseUrl: '' })),
    setBaseUrl: vi.fn(),
    setTimeout: vi.fn(),
    rawRequest: vi.fn(),
  },
  ApiClient: class {
    get = mockGet
    post = mockPost
  },
}))

vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({
    error: vi.fn(),
    warn: vi.fn(),
    info: vi.fn(),
    debug: vi.fn(),
  }),
}))

const mockShowSubtleErrorNotification = vi.fn()
vi.mock('@/utils/cacheManagement', () => ({
  showSubtleErrorNotification: (...args: unknown[]) =>
    mockShowSubtleErrorNotification(...args),
}))

vi.mock('@/config/ssot-config', () => ({
  getApiBase: () => '',
}))

vi.mock('@/composables/usePollingJob', () => ({
  usePollingJob: () => ({
    start: vi.fn(),
    stop: vi.fn(),
    isRunning: { value: false },
  }),
}))

vi.mock('@/composables/useLoadingState', () => ({
  useLoadingState: () => ({
    isLoading: { value: false },
    wrap: async (fn: () => Promise<void>) => fn(),
  }),
}))

// The #23023 contract: an HttpError shows its backend detail or the fallback, never its `HTTP <status>` log text.
vi.mock('@/utils/errorExtract', async () => {
  const { httpErrorText } = await import('@autobot/ui')
  return { extractApiErrorMessage: (err: unknown, fallback: string) => httpErrorText(err, fallback) }
})

describe('useAutoResearch', () => {
  beforeAll(async () => {
    await loadLocaleMessages('en')
  })

  beforeEach(() => {
    vi.clearAllMocks()
    mockGet.mockReset()
    mockPost.mockReset()
    mockCall.mockReset()
    mockShowSubtleErrorNotification.mockReset()
  })

  it('fetchExperiments populates experiments ref', async () => {
    mockGet.mockResolvedValue({
      experiments: [{ id: 'e1', state: 'completed', hypothesis: 'test' }],
    })

    const { experiments, fetchExperiments } = useAutoResearch()
    await fetchExperiments()

    expect(experiments.value).toHaveLength(1)
    expect(experiments.value[0].id).toBe('e1')
  })

  it('fetchStats populates stats ref', async () => {
    mockGet.mockResolvedValue({
      total_experiments: 10,
      kept: 3,
      best_val_bpb: 4.5,
    })

    const { stats, fetchStats } = useAutoResearch()
    await fetchStats()

    expect(stats.value).not.toBeNull()
    expect(stats.value!.total_experiments).toBe(10)
  })

  it('reads the pending autoresearch rows of the approval record', async () => {
    mockCall.mockResolvedValue([
      {
        id: 'ap-1',
        risk_tier: 'medium',
        context: { session_id: 's1', experiment_id: 'e1', details: { metrics: { improvement_pct: 6.8 } } },
      },
    ])

    const { pendingApprovals, fetchPendingApprovals } = useAutoResearch()
    await fetchPendingApprovals()

    expect(mockCall).toHaveBeenCalledWith(...PENDING_READ)
    expect(pendingApprovals.value).toEqual([
      { id: 'ap-1', session_id: 's1', experiment_id: 'e1', risk_tier: 'medium', metrics: { improvement_pct: 6.8 } },
    ])
  })

  it('drops an older read that ends after a newer one', async () => {
    let endOlderRead: (rows: unknown[]) => void = () => {}
    mockCall.mockReturnValueOnce(new Promise((resolve) => (endOlderRead = resolve))).mockResolvedValueOnce([])
    const research = useAutoResearch()

    const older = research.fetchPendingApprovals()
    await research.fetchPendingApprovals()
    endOlderRead([{ id: 'ap-1', context: { session_id: 's1', experiment_id: 'e1' } }])
    await older

    expect(research.pendingApprovals.value).toEqual([])
  })

  it.each(['approve', 'reject'] as const)('%s decides the record and reads the list again', async (verb) => {
    mockCall.mockImplementation((method: string) => Promise.resolve(method === 'get' ? [] : {}))
    const research = useAutoResearch()

    await (verb === 'approve' ? research.approveExperiment : research.rejectExperiment)('ap-1')

    const decision = { path: { approval_id: 'ap-1' }, body: {} }
    expect(mockCall).toHaveBeenCalledWith('post', `/api/approval-gates/{approval_id}/${verb}`, decision)
    expect(mockCall).toHaveBeenCalledWith(...PENDING_READ)
  })

  it.each([
    [400, en.autoResearch.errors.decisionClosed],
    [403, en.autoResearch.errors.decisionRefused],
    [500, en.autoResearch.errors.decisionFailed],
  ])('a decision answered %s says why, reads the list again and frees the card', async (status, message) => {
    mockCall.mockImplementation((method: string) =>
      method === 'get' ? Promise.resolve([]) : Promise.reject(new HttpError(status)),
    )
    const research = useAutoResearch()

    const decided = research.approveExperiment('ap-1')
    expect(research.decidingApprovals.value.has('ap-1')).toBe(true)
    await decided

    expect(mockShowSubtleErrorNotification).toHaveBeenCalledExactlyOnceWith('AutoResearch', message, 'warning')
    expect(mockCall).toHaveBeenCalledWith(...PENDING_READ)
    expect(research.decidingApprovals.value.size).toBe(0)
  })

  it('fetchExperiments sets error ref and shows notification on failure', async () => {
    mockGet.mockRejectedValue(new Error('network timeout'))

    const { error, fetchExperiments } = useAutoResearch()
    await fetchExperiments()

    expect(error.value).toBe('network timeout')
    expect(mockShowSubtleErrorNotification).toHaveBeenCalledExactlyOnceWith('AutoResearch', 'network timeout', 'warning')
  })

  it('fetchStats sets error ref and shows notification on failure', async () => {
    mockGet.mockRejectedValue(new Error('stats unavailable'))

    const { error, fetchStats } = useAutoResearch()
    await fetchStats()

    expect(error.value).toBe('stats unavailable')
    expect(mockShowSubtleErrorNotification).toHaveBeenCalledExactlyOnceWith('AutoResearch', 'stats unavailable', 'warning')
  })

  it('fetchExperiments resets loading to false after failure', async () => {
    mockGet.mockRejectedValue(new Error('err'))

    const { loading, fetchExperiments } = useAutoResearch()
    await fetchExperiments()

    expect(loading.value).toBe(false)
  })

  it('fetchExperiments resets loading to false on success', async () => {
    mockGet.mockResolvedValue({ experiments: [] })

    const { loading, fetchExperiments } = useAutoResearch()
    await fetchExperiments()

    expect(loading.value).toBe(false)
  })
})
