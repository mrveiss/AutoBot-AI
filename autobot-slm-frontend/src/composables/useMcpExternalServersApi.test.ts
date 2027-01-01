// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #16825, moved with the MCP servers screen (#17814): the routes of api/mcp_external_servers.py.

import { describe, it, expect, vi } from 'vitest'
import { backendClient } from '@/testing/mockAutobotBackendClient'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

import { useMcpExternalServersApi } from './useMcpExternalServersApi'

describe('useMcpExternalServersApi', () => {
  it('lists the servers, empty when the field is missing, and lets a failure through', async () => {
    backendClient.get
      .mockResolvedValueOnce({ servers: [{ server_id: 'a' }] })
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(new Error('down'))
    const { list } = useMcpExternalServersApi()
    expect(await list()).toEqual([{ server_id: 'a' }])
    expect(await list()).toEqual([])
    await expect(list()).rejects.toThrow('down')
    expect(backendClient.get).toHaveBeenCalledWith('/mcp/external_servers')
  })

  it('creates, updates and deletes on the server routes', async () => {
    const api = useMcpExternalServersApi()
    const input = { name: 'n', transport: 'stdio' as const, command: 'c', enabled: true }
    await api.create(input)
    await api.update('srv 1', { enabled: false })
    await api.remove('srv-1')
    expect(backendClient.post).toHaveBeenCalledWith('/mcp/external_servers', input)
    expect(backendClient.put).toHaveBeenCalledWith('/mcp/external_servers/srv%201', { enabled: false })
    expect(backendClient.delete).toHaveBeenCalledWith('/mcp/external_servers/srv-1')
  })
})
