// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The tokens with which outside MCP clients reach AutoBot's own tools (#22217). A new token is returned by the
 * server once and is never kept here: whoever creates it shows it and lets go of it.
 */
import { ref } from 'vue'
import { createLogger } from '@autobot/ui'
import { createAutobotBackendClient } from '@/composables/useAutobotApi'

/** One token of GET /api/mcp/tokens (api/mcp_token_admin.py); the SLM has no generated types of the main backend. */
export interface McpClientToken {
  token_id: string
  label: string
  scopes: string[]
  created_at: number
  last_used: number | null
}

/** What POST /api/mcp/tokens answers: the only time the full token is sent. */
export interface CreatedMcpClientToken {
  token_id: string
  token: string
  scopes: string[]
  label: string
}

/** The scopes the server accepts (`_VALID_SCOPES` in api/mcp_token_admin.py). */
export const MCP_TOKEN_SCOPES = ['kb', 'memory', 'agents', 'code'] as const
export type McpTokenScope = (typeof MCP_TOKEN_SCOPES)[number]

const logger = createLogger('useMcpClientTokens')

export function useMcpClientTokens() {
  const client = createAutobotBackendClient()
  /** null until the list was read. */
  const tokens = ref<McpClientToken[] | null>(null)
  const loading = ref(false)
  const loadFailed = ref(false)
  let newest = 0

  /** Read the list. Only the newest read counts: an older answer may lack the token just made. */
  async function load(): Promise<void> {
    const mine = ++newest
    loading.value = true
    loadFailed.value = false
    try {
      const listed: { tokens: McpClientToken[] } = await client.get('/mcp/tokens')
      if (mine === newest) tokens.value = listed.tokens
    } catch (err) {
      if (mine !== newest) return
      loadFailed.value = true
      logger.error('Could not list the MCP client tokens', err)
    } finally {
      if (mine === newest) loading.value = false
    }
  }

  async function create(label: string, scopes: McpTokenScope[]): Promise<CreatedMcpClientToken> {
    return await client.post('/mcp/tokens', { label, scopes })
  }

  return { tokens, loading, loadFailed, load, create }
}
