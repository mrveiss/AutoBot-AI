// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Regression tests for #5200 — KnowledgeRepository connector-endpoint
 * response-shape handling.
 *
 * Backend returns wrapped pairs (`{config, status}` and `{connector_id, config}`)
 * that must be unpacked into the flat shapes callers declare.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { KnowledgeRepository } from '../KnowledgeRepository'
import type { ConnectorConfig, ConnectorStatus } from '@/types/knowledgeBase'

// Partial: KnowledgeRepository loads the typed ApiClient, which reads the real config at import (#21886).
vi.mock('@/config/ssot-config', async importOriginal => ({
  ...(await importOriginal<typeof import('@/config/ssot-config')>()),
  getApiBase: () => '/api',
  getBackendUrl: () => ''
}))

function mkConfig(id: string, name = 'demo'): ConnectorConfig {
  return {
    connector_id: id,
    name,
    connector_type: 'file_server',
    enabled: true,
    target: '/data/test',
    verification_mode: 'none',
    schedule_cron: null,
    include_patterns: [],
    exclude_patterns: [],
    tier: 0,
    created_at: '2026-04-18T00:00:00Z',
    updated_at: '2026-04-18T00:00:00Z'
  } as unknown as ConnectorConfig
}

function mkStatus(connector_id: string): ConnectorStatus {
  return {
    connector_id,
    is_healthy: true,
    last_sync_at: null,
    last_sync_status: 'never',
    documents_count: 0
  } as unknown as ConnectorStatus
}

describe('KnowledgeRepository connector endpoints (#5200)', () => {
  let repo: KnowledgeRepository
  let getSpy: ReturnType<typeof vi.fn>
  let postSpy: ReturnType<typeof vi.fn>
  let putSpy: ReturnType<typeof vi.fn>

  beforeEach(() => {
    repo = new KnowledgeRepository()
    getSpy = vi.fn()
    postSpy = vi.fn()
    putSpy = vi.fn()
    // @ts-expect-error - override inherited methods for unit test isolation
    repo.get = getSpy
    // @ts-expect-error - override inherited methods for unit test isolation
    repo.post = postSpy
    // @ts-expect-error - override inherited methods for unit test isolation
    repo.put = putSpy
  })

  describe('listConnectors — unpacks {config, status} pairs', () => {
    it('splits backend-wrapped pairs into flat configs + statuses map', async () => {
      const cfg1 = mkConfig('id-1', 'first')
      const cfg2 = mkConfig('id-2', 'second')
      const st1 = mkStatus('id-1')
      const st2 = mkStatus('id-2')
      getSpy.mockResolvedValue({
        data: {
          connectors: [
            { config: cfg1, status: st1 },
            { config: cfg2, status: st2 }
          ],
          total: 2
        }
      })

      const result = await repo.listConnectors()

      expect(result.connectors).toHaveLength(2)
      expect(result.connectors[0]).toEqual(cfg1)
      expect(result.connectors[1]).toEqual(cfg2)
      expect(result.statuses).toEqual({ 'id-1': st1, 'id-2': st2 })
    })

    it('returns empty structures on empty backend response', async () => {
      getSpy.mockResolvedValue({ data: { connectors: [], total: 0 } })

      const result = await repo.listConnectors()

      expect(result.connectors).toEqual([])
      expect(result.statuses).toEqual({})
    })

    it('skips entries with missing config.connector_id', async () => {
      const cfg = mkConfig('id-1')
      const st = mkStatus('id-1')
      getSpy.mockResolvedValue({
        data: {
          connectors: [
            { config: cfg, status: st },
            // Malformed entry — no connector_id
            { config: {} as unknown as ConnectorConfig, status: st },
            // Missing status
            null as unknown as { config: ConnectorConfig; status: ConnectorStatus }
          ],
          total: 3
        }
      })

      const result = await repo.listConnectors()

      expect(result.connectors).toHaveLength(1)
      expect(result.connectors[0].connector_id).toBe('id-1')
      expect(result.statuses).toEqual({ 'id-1': st })
    })

    it('handles nullish data payload gracefully', async () => {
      getSpy.mockResolvedValue({ data: null })

      const result = await repo.listConnectors()

      expect(result.connectors).toEqual([])
      expect(result.statuses).toEqual({})
    })
  })

  describe('createConnector — extracts wrapped config', () => {
    it('unwraps {connector_id, config} response into flat ConnectorConfig', async () => {
      const cfg = mkConfig('new-id', 'created')
      postSpy.mockResolvedValue({
        data: { connector_id: 'new-id', config: cfg }
      })

      const result = await repo.createConnector({ name: 'created' })

      expect(result).toEqual(cfg)
      expect(postSpy).toHaveBeenCalledWith('/api/knowledge_base/connectors', {
        name: 'created'
      })
    })
  })

  describe('updateConnector — extracts wrapped config', () => {
    it('unwraps {connector_id, config} response into flat ConnectorConfig', async () => {
      const cfg = mkConfig('existing-id', 'updated')
      putSpy.mockResolvedValue({
        data: { connector_id: 'existing-id', config: cfg }
      })

      const result = await repo.updateConnector('existing-id', {
        name: 'updated'
      })

      expect(result).toEqual(cfg)
      expect(putSpy).toHaveBeenCalledWith(
        '/api/knowledge_base/connectors/existing-id',
        { name: 'updated' }
      )
    })
  })

  describe('testConnector — translates {healthy} into {success, message} (#5203)', () => {
    it('maps healthy=true to success=true with "Connection healthy" message', async () => {
      postSpy.mockResolvedValue({
        data: { connector_id: 'id-1', healthy: true }
      })

      const result = await repo.testConnector('id-1')

      expect(result).toEqual({
        success: true,
        message: 'Connection OK'
      })
      expect(postSpy).toHaveBeenCalledWith(
        '/api/knowledge_base/connectors/id-1/test'
      )
    })

    it('maps healthy=false to success=false with "Connection failed" message', async () => {
      postSpy.mockResolvedValue({
        data: { connector_id: 'id-2', healthy: false }
      })

      const result = await repo.testConnector('id-2')

      expect(result).toEqual({
        success: false,
        message: 'Connection failed'
      })
    })
  })

  describe('syncConnector — returns backend enqueue shape (#5204)', () => {
    it('returns the {connector_id, status, incremental} payload directly', async () => {
      postSpy.mockResolvedValue({
        data: {
          connector_id: 'id-1',
          status: 'sync_started',
          incremental: true
        }
      })

      const result = await repo.syncConnector('id-1')

      expect(result).toEqual({
        connector_id: 'id-1',
        status: 'sync_started',
        incremental: true
      })
      expect(postSpy).toHaveBeenCalledWith(
        '/api/knowledge_base/connectors/id-1/sync?incremental=true'
      )
    })

    it('forwards incremental=false to the backend', async () => {
      postSpy.mockResolvedValue({
        data: {
          connector_id: 'id-2',
          status: 'sync_started',
          incremental: false
        }
      })

      const result = await repo.syncConnector('id-2', false)

      expect(result.incremental).toBe(false)
      expect(postSpy).toHaveBeenCalledWith(
        '/api/knowledge_base/connectors/id-2/sync?incremental=false'
      )
    })
  })

  describe('startConnectorOAuth — #9019 OAuth flow', () => {
    it('POSTs to the provider authorize endpoint and returns the URL', async () => {
      postSpy.mockResolvedValue({
        data: {
          authorize_url: 'https://accounts.google.com/o/oauth2/v2/auth?x=1',
          state: 'st8',
          connector_id: 'conn-uuid'
        }
      })

      const result = await repo.startConnectorOAuth(
        'google',
        'https://localhost/api/knowledge_base/connectors/oauth/callback',
        ['drive.readonly']
      )

      expect(result.authorize_url).toContain('accounts.google.com')
      expect(result.connector_id).toBe('conn-uuid')
      expect(postSpy).toHaveBeenCalledWith(
        '/api/knowledge_base/connectors/oauth/google/authorize',
        {
          redirect_uri:
            'https://localhost/api/knowledge_base/connectors/oauth/callback',
          scopes: ['drive.readonly']
        }
      )
    })

    it('sends scopes:null when none supplied and url-encodes the provider', async () => {
      postSpy.mockResolvedValue({
        data: { authorize_url: 'https://x', state: 's', connector_id: 'c' }
      })

      await repo.startConnectorOAuth('git lab', 'https://localhost/cb')

      expect(postSpy).toHaveBeenCalledWith(
        '/api/knowledge_base/connectors/oauth/git%20lab/authorize',
        { redirect_uri: 'https://localhost/cb', scopes: null }
      )
    })
  })
})
