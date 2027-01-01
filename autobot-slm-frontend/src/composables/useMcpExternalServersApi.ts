// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * External MCP servers on the main backend (api/mcp_external_servers.py). A credential is only ever sent: the
 * server answers `has_credential`, never the value. Moved from the main app with its screen (#16825, #17815).
 */

import { useAutobotApi, createAutobotBackendClient } from '@/composables/useAutobotApi'
import type { MCPServer } from '@/composables/autobotAdminModels'

export type McpTransport = 'stdio' | 'sse' | 'streamable_http'
export type McpAuthType = 'BearerAuth' | 'ApiKeyAuth' | 'BasicAuth' | ''

export interface McpServerUpdateInput {
  name?: string
  enabled?: boolean
  command?: string
  url?: string
  auth_type?: McpAuthType
  credentials?: Record<string, string>
  allowed_roles?: string[]
}

export interface McpServerCreateInput extends McpServerUpdateInput {
  name: string
  transport: McpTransport
  enabled: boolean
}

const BASE = '/mcp/external_servers'

export function useMcpExternalServersApi() {
  const client = createAutobotBackendClient()
  const { getMCPServers: list } = useAutobotApi()

  async function create(input: McpServerCreateInput): Promise<MCPServer> {
    return await client.post(BASE, input)
  }

  async function update(serverId: string, input: McpServerUpdateInput): Promise<MCPServer> {
    return await client.put(`${BASE}/${encodeURIComponent(serverId)}`, input)
  }

  async function remove(serverId: string): Promise<void> {
    await client.delete(`${BASE}/${encodeURIComponent(serverId)}`)
  }

  return { list, create, update, remove }
}
