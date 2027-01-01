// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Tests for useAuditApi — GH#7538

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useAuditApi, useAuditState } from '../useAuditApi'

const mockGet = vi.fn()
const mockCall = vi.fn()

vi.mock('@/plugins/api', () => ({
  useApiClient: () => ({ call: mockCall, get: mockGet, post: vi.fn(), put: vi.fn(), delete: vi.fn(), patch: vi.fn() }),
}))

vi.mock('@/utils/cacheManagement', () => ({
  showSubtleErrorNotification: vi.fn(),
}))

vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({
    debug: vi.fn(),
    error: vi.fn(),
    warn: vi.fn(),
    info: vi.fn(),
  }),
}))

vi.mock('@/config/ssot-config', () => ({
  getApiBase: () => '/api',
}))

vi.mock('@/composables/usePollingJob', () => ({
  usePollingJob: () => ({ start: vi.fn(), stop: vi.fn() }),
}))

vi.mock('@/composables/useLoadingState', () => ({
  useLoadingState: () => ({
    isLoading: { value: false },
    wrap: async (fn: () => Promise<void>) => fn(),
  }),
}))

const FAKE_RESPONSE = {
  success: true,
  total_returned: 2,
  has_more: false,
  entries: [
    { id: '1', operation: 'login', result: 'denied', timestamp: '2026-01-01T00:00:00Z' },
    { id: '2', operation: 'access', result: 'error', timestamp: '2026-01-01T01:00:00Z' },
  ],
  query: {},
}

describe('useAuditApi.getFailedOperations', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('returns the failed-operations list when the API returns data', async () => {
    mockGet.mockResolvedValue(FAKE_RESPONSE)

    const api = useAuditApi()
    const result = await api.getFailedOperations(24, 'denied')

    expect(result).not.toBeNull()
    expect(result!.success).toBe(true)
    expect(result!.entries).toHaveLength(2)
    expect(result!.entries[0].operation).toBe('login')
  })

  it('calls the correct endpoint with hours and result_filter params', async () => {
    mockGet.mockResolvedValue(FAKE_RESPONSE)

    const api = useAuditApi()
    await api.getFailedOperations(48, 'error')

    expect(mockGet).toHaveBeenCalledWith(
      '/api/audit/failures?hours=48&result_filter=error'
    )
  })

  it('returns null when the API call throws', async () => {
    mockGet.mockRejectedValue(new Error('network error'))

    const api = useAuditApi()
    const result = await api.getFailedOperations()

    expect(result).toBeNull()
  })

  it('does NOT call .json() on the response (no double-parse)', async () => {
    const mockResponse = {
      ...FAKE_RESPONSE,
      json: vi.fn(() => Promise.resolve(null)),
    }
    mockGet.mockResolvedValue(mockResponse)

    const api = useAuditApi()
    const result = await api.getFailedOperations()

    expect(mockResponse.json).not.toHaveBeenCalled()
    expect(result!.entries).toHaveLength(2)
  })

  it('uses default params (24h, denied) when called with no arguments', async () => {
    mockGet.mockResolvedValue(FAKE_RESPONSE)

    const api = useAuditApi()
    await api.getFailedOperations()

    expect(mockGet).toHaveBeenCalledWith(
      '/api/audit/failures?hours=24&result_filter=denied'
    )
  })
})

describe('useAuditApi figures over unfinished records (#20665)', () => {
  const row = (id: string, result: string) => ({ id, operation: 'op', result, timestamp: 1 })

  async function loaded(results: string[]) {
    mockGet.mockImplementation(() => {
      return Promise.resolve({
        success: true,
        total_returned: results.length,
        has_more: false,
        entries: results.map((r, i) => row(String(i), r)),
        query: {},
      })
    })
    const api = useAuditState()
    await api.loadLogs()
    return api
  }

  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('an attempted row beside a success is no failure', async () => {
    const api = await loaded(['attempted', 'success'])

    expect(api.failedEntries.value).toHaveLength(0)
  })

  it('an attempted row beside a failure leaves one failure', async () => {
    const api = await loaded(['attempted', 'failed'])

    expect(api.failedEntries.value).toHaveLength(1)
  })

  it('an outcome outside the vocabulary is no failure', async () => {
    const api = await loaded(['approved', 'verified', 'failed'])

    expect(api.failedEntries.value).toHaveLength(1)
  })

  it('a lone attempted row is no failure', async () => {
    const api = await loaded(['attempted'])

    expect(api.failedEntries.value).toHaveLength(0)
  })
})

describe('useAuditState statistics (#21513)', () => {
  const figures = { total_entries: 90, success_count: 80, success_rate: 89, top_operations: [], top_users: [] }
  const statisticsUrls = () => mockGet.mock.calls.map((c) => String(c[0])).filter((u) => u.includes('/audit/statistics'))

  beforeEach(() => {
    vi.clearAllMocks()
    mockGet.mockImplementation((url: string) =>
      Promise.resolve(
        url.startsWith('/api/audit/statistics')
          ? { success: true, statistics: figures, vm_info: { vm_source: 'x', vm_name: 'y' } }
          : { success: true, total_returned: 0, has_more: false, query: {}, entries: [] }
      )
    )
  })

  it('asks for the time range and filters of the list, without its result filter and paging', async () => {
    const api = useAuditState()
    await api.setFilter({ operation: 'file.delete', userId: 'bob', sessionId: 's1', vmName: 'redis', result: 'denied' })

    const query = new URLSearchParams(statisticsUrls()[0].split('?')[1])
    expect([...query.keys()].sort()).toEqual(['end_time', 'operation', 'session_id', 'start_time', 'user_id', 'vm_name'])
    expect(query.get('user_id')).toBe('bob')
    expect(api.statistics.value).toEqual(figures)
  })

  it('reads the statistics again when the filters are reset', async () => {
    const api = useAuditState()
    await api.resetFilter()

    expect(statisticsUrls()).toHaveLength(1)
  })

  it('drops the figures and reports a failed request, and recovers on retry', async () => {
    const api = useAuditState()
    await api.loadStatistics()
    mockGet.mockImplementationOnce(() => Promise.reject(new Error('503')))
    await api.loadStatistics()
    expect(api.statisticsFailed.value).toBe(true)
    expect(api.statistics.value).toBeNull()
    await api.loadStatistics()
    expect(api.statisticsFailed.value).toBe(false)
    expect(api.statistics.value).toEqual(figures)
  })

  it('ignores a slower answer for an earlier request', async () => {
    let release: (value: unknown) => void = () => {}
    mockGet.mockImplementationOnce(() => new Promise((resolve) => (release = resolve)))
    const api = useAuditState()
    const slow = api.loadStatistics()
    await api.loadStatistics()
    release({ success: true, statistics: { ...figures, total_entries: 1 }, vm_info: {} })
    await slow

    expect(api.statistics.value).toEqual(figures)
  })
})

describe('useAuditState rows and times (#21513)', () => {
  const row = (id: string, result: string, result_group: string) => ({ id, operation: 'op', result, result_group, timestamp: 1 })
  const page = (entries: unknown[]) => ({ success: true, total_returned: entries.length, has_more: false, query: {}, entries })

  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('counts a row as what the server says it is', async () => {
    mockGet.mockResolvedValue(page([row('1', 'failure', 'failed'), row('2', 'blocked', 'denied'), row('3', 'approved', 'other')]))
    const api = useAuditState()
    await api.loadLogs()

    expect(api.failedEntries.value.map((e) => e.id)).toEqual(['1', '2'])
    expect(api.deniedEntries.value.map((e) => e.id)).toEqual(['2'])
  })

  it('ignores a slower answer for an earlier list request', async () => {
    let release: (value: unknown) => void = () => {}
    mockGet.mockImplementationOnce(() => new Promise((resolve) => (release = resolve)))
    mockGet.mockResolvedValue(page([row('new', 'success', 'success')]))
    const api = useAuditState()
    const slow = api.loadLogs()
    await api.loadLogs()
    release(page([row('old', 'success', 'success')]))
    await slow

    expect(api.entries.value.map((e) => e.id)).toEqual(['new'])
  })

  it('sends a custom time as the instant it names locally', async () => {
    mockGet.mockResolvedValue(page([]))
    const api = useAuditState()
    await api.setFilter({ dateRange: 'custom', startDate: '2026-10-01T00:00' })

    const url = String(mockGet.mock.calls.find((c) => String(c[0]).includes('/audit/logs'))![0])
    expect(new URLSearchParams(url.split('?')[1]).get('start_time')).toBe(new Date('2026-10-01T00:00').toISOString())
  })
})

describe('useAuditApi.queryEventLogs', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('calls GET /api/admin/event-logs with the filter, limit and offset as the query', async () => {
    const page = { events: [], count: 0, limit: 50, offset: 100, available_event_types: [] }
    mockCall.mockResolvedValue(page)
    const query = { user_id: 'alice', event_type: 'user.login', limit: 50, offset: 100 }

    const result = await useAuditApi().queryEventLogs(query)

    expect(mockCall).toHaveBeenCalledTimes(1)
    expect(mockCall).toHaveBeenCalledWith('get', '/api/admin/event-logs', { query })
    expect(result).toBe(page)
  })

  it('sends an empty query for no filters', async () => {
    mockCall.mockResolvedValue({ events: [] })

    await useAuditApi().queryEventLogs()

    expect(mockCall).toHaveBeenCalledWith('get', '/api/admin/event-logs', { query: {} })
  })

  it('returns null when the call fails', async () => {
    mockCall.mockRejectedValue(new Error('403'))

    expect(await useAuditApi().queryEventLogs()).toBeNull()
  })
})

describe('useAuditApi audit chain (#22006)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('reads the status, and answers null, not a clean chain, when the call fails', async () => {
    const status = { last_result: null, head_seq: 0 }
    mockCall.mockResolvedValueOnce(status).mockRejectedValueOnce(new Error('503'))

    expect(await useAuditApi().getChainStatus()).toBe(status)
    expect(mockCall).toHaveBeenCalledWith('get', '/api/audit/integrity')
    expect(await useAuditApi().getChainStatus()).toBeNull()
  })

  it('verifies through the verify route and lets a refusal reach the caller', async () => {
    const refused = new Error('409')
    mockCall.mockRejectedValue(refused)

    await expect(useAuditApi().verifyChain()).rejects.toBe(refused)
    expect(mockCall).toHaveBeenCalledWith('post', '/api/audit/integrity/verify', expect.anything())
  })
})

describe('useAuditApi.getCommandHistory', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('calls GET /api/security/command-history with user and limit and returns the entries', async () => {
    const entry = { timestamp: 't', user: 'bob', action: 'command.execute', outcome: 'success', details: {} }
    mockCall.mockResolvedValue({ success: true, command_history: [entry], count: 1 })

    const result = await useAuditApi().getCommandHistory({ user: 'bob', limit: 50 })

    expect(mockCall).toHaveBeenCalledWith('get', '/api/security/command-history', { query: { user: 'bob', limit: 50 } })
    expect(result).toEqual([entry])
  })

  it('returns null when the call fails', async () => {
    mockCall.mockRejectedValue(new Error('500'))

    expect(await useAuditApi().getCommandHistory()).toBeNull()
  })
})
