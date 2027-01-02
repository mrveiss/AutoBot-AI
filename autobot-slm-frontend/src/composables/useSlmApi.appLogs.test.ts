// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Issue #11302 — Application-log viewer.
 *
 * getAppLogs() calls GET /monitoring/app-logs with the query params required by
 * the backend allowlist-mapped endpoint and returns the parsed AppLogsResponse
 * untouched.
 *
 * Post #12420 Phase 2 batch 5 the composable routes through the canonical
 * `slmApiClient` (via `rawRequest`), so this test drives that seam and asserts
 * the query string reaches the client and the parsed body is returned.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { jsonResponse } from './slmApiClient.testHelper'

const mockRaw = vi.fn()

vi.mock('@/utils/ApiClient', () => ({
  slmApiClient: { rawRequest: (...args: unknown[]) => mockRaw(...args) },
  default: { rawRequest: (...args: unknown[]) => mockRaw(...args) },
}))

import { useSlmApi } from './useSlmApi'

describe('useSlmApi.getAppLogs (#11302)', () => {
  beforeEach(() => {
    mockRaw.mockReset()
  })

  it('sends node_id and service as required query params', async () => {
    mockRaw.mockResolvedValue(
      jsonResponse({ entries: [], total: 0, page: 1, per_page: 100, node_id: 'node-1', service: 'backend', log_available: true })
    )

    const api = useSlmApi()
    await api.getAppLogs({ node_id: 'node-1', service: 'backend' })

    expect(mockRaw).toHaveBeenCalledTimes(1)
    const [url, opts] = mockRaw.mock.calls[0] as [string, { method: string }]
    expect(url).toContain('/monitoring/app-logs?')
    expect(url).toContain('node_id=node-1')
    expect(url).toContain('service=backend')
    expect(opts.method).toBe('GET')
  })

  it('omits optional filters when not provided', async () => {
    mockRaw.mockResolvedValue(
      jsonResponse({ entries: [], total: 0, page: 1, per_page: 100, node_id: 'node-1', service: 'backend', log_available: true })
    )

    const api = useSlmApi()
    await api.getAppLogs({ node_id: 'node-1', service: 'backend' })

    const [url] = mockRaw.mock.calls[0] as [string]
    expect(url).not.toContain('severity=')
    expect(url).not.toContain('q=')
  })

  it('includes severity, hours, q, page and per_page when provided', async () => {
    mockRaw.mockResolvedValue(
      jsonResponse({ entries: [], total: 0, page: 2, per_page: 50, node_id: 'node-1', service: 'mcp-bridge@worker1', log_available: true })
    )

    const api = useSlmApi()
    await api.getAppLogs({
      node_id: 'node-1',
      service: 'mcp-bridge@worker1',
      severity: 'error',
      hours: 24,
      q: 'disk',
      page: 2,
      per_page: 50,
    })

    const [url] = mockRaw.mock.calls[0] as [string]
    expect(url).toContain('service=mcp-bridge%40worker1')
    expect(url).toContain('severity=error')
    expect(url).toContain('hours=24')
    expect(url).toContain('q=disk')
    expect(url).toContain('page=2')
    expect(url).toContain('per_page=50')
  })

  it('returns the parsed AppLogsResponse from the backend', async () => {
    const backendResponse = {
      entries: [
        { line_number: 1, timestamp: '2026-07-23T10:00:00+00:00', timestamp_inherited: false, severity: 'ERROR', message: 'boom' },
      ],
      total: 1,
      page: 1,
      per_page: 100,
      node_id: 'node-1',
      service: 'backend',
      log_available: true,
    }
    mockRaw.mockResolvedValue(jsonResponse(backendResponse))

    const api = useSlmApi()
    const result = await api.getAppLogs({ node_id: 'node-1', service: 'backend' })

    expect(result).toEqual(backendResponse)
  })
})

describe('useSlmApi.getAppLogServices (#22159)', () => {
  it('asks for the services of one node', async () => {
    mockRaw.mockReset()
    mockRaw.mockResolvedValue(jsonResponse({ node_id: 'node-1', services: ['ai-stack'] }))

    await expect(useSlmApi().getAppLogServices('node-1')).resolves.toEqual({ node_id: 'node-1', services: ['ai-stack'] })

    const [url, opts] = mockRaw.mock.calls[0] as [string, { method: string }]
    expect(url).toMatch(/\/monitoring\/app-logs\/services\?node_id=node-1$/)
    expect(opts.method).toBe('GET')
  })
})
