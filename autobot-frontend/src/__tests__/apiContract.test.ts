// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * API-contract guard for the main console (#22613): every HTTP call must name a route AND
 * a method that the generated `api.ts` declares. Calls to the SLM client are checked
 * against the SLM `api.ts`. A stale `api.ts` is never allowlisted; regenerate it.
 *
 * Extraction and matching live in the shared kit (`libs/autobot-ui/src/testing`), which
 * the SLM console's spec also uses. WebSocket routes are not in either `api.ts` and are
 * out of scope here (phase 2).
 */

import ts from 'typescript'
import { parse } from 'vue/compiler-sfc'
import { describe, expect, it } from 'vitest'
import {
  checkApiContract,
  mainAppRouting,
  type ContractReport,
  type FrozenEntry,
  type Parsers,
} from '../../../libs/autobot-ui/src/testing/apiContract'
import { PLANTED_SAMPLES, outcomeOf } from '../../../libs/autobot-ui/src/testing/apiContractSamples'

const parsers: Parsers = {
  ts: ts as unknown as Parsers['ts'],
  parseSfc: parse as unknown as Parsers['parseSfc'],
}

// Raw sources: `?raw` imports register this spec in the module graph, so `vitest related`
// selects it whenever a call-site file or an api.ts changes.
const sourceModules = import.meta.glob(
  [
    '../**/*.{ts,vue,js}',
    '!../**/__tests__/**',
    '!../**/*.{test,spec}.*',
    '!../**/*.stories.*',
    '!../**/*.d.ts',
    '!../test/**',
    '!../testing/**',
    '!../**/mocks/**',
    '!../types/generated/**',
  ],
  { query: '?raw', import: 'default', eager: true },
) as Record<string, string>
const mainApiTs = import.meta.glob('../types/generated/api.ts', { query: '?raw', import: 'default', eager: true }) as Record<string, string>
const slmApiTs = import.meta.glob('../../../autobot-slm-frontend/src/types/generated/api.ts', {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>

/** Calls waiting on a backend route or an owner decision. Shrink-only: a stale entry fails. */
const FROZEN: FrozenEntry[] = [
  { file: 'composables/useBrowserAutomation.ts', method: 'post', path: '/api/browser/launch', home: '#18747' },
  { file: 'composables/useBrowserAutomation.ts', method: 'post', path: '/api/browser/type', home: '#18747' },
  { file: 'composables/useBrowserAutomation.ts', method: 'post', path: '/api/browser/execute', home: '#18747' },
  { file: 'composables/useBrowserAutomation.ts', method: 'post', path: '/api/browser/automation/run', home: '#18747' },
  { file: 'composables/useCodeIntelligence.ts', method: 'get', path: '/api/code-intelligence/history', home: '#18748' },
  { file: 'composables/useCodeIntelligence.ts', method: 'get', path: '/api/code-intelligence/analysis/{p}', home: '#18751' },
  { file: 'composables/useCodeIntelligence.ts', method: 'get', path: '/api/code-intelligence/trends', home: '#18751' },
  { file: 'composables/useCodeIntelligence.ts', method: 'post', path: '/api/code-intelligence/compare', home: '#18751' },
  { file: 'composables/useCodeIntelligence.ts', method: 'delete', path: '/api/code-intelligence/analysis/{p}', home: '#18751' },
  { file: 'composables/useCodeIntelligence.ts', method: 'post', path: '/api/code-intelligence/batch-analyze', home: '#18751' },
  { file: 'components/knowledge/KnowledgeResearchPanel.vue', method: 'post', path: '/api/knowledge/verification/approve', home: '#12419' },
  { file: 'composables/useBatchProcessing.ts', method: 'post', path: '/api/batch-jobs/{p}/cancel', home: '#18751' },
  { file: 'models/repositories/KnowledgeRepository.ts', method: 'get', path: '/api/knowledge_base/documents/{p}/similar', home: '#18751' },
  // Fixed by an open PR: whichever lands second deletes these entries.
  { file: 'models/repositories/KnowledgeRepository.ts', method: 'get', path: '/api/knowledge_base/categories/{p}/documents', home: 'PR #22657' },
  { file: 'models/repositories/KnowledgeRepository.ts', method: 'get', path: '/api/knowledge_base/suggestions', home: 'PR #22657' },
  { file: 'models/repositories/SystemRepository.ts', method: 'post', path: '/api/system/restart', home: 'PR #22624' },
  { file: 'models/repositories/SystemRepository.ts', method: 'post', path: '/api/system/shutdown', home: 'PR #22624' },
  { file: 'models/repositories/SystemRepository.ts', method: 'post', path: '/api/system/backup/create', home: 'PR #22624' },
  { file: 'models/repositories/SystemRepository.ts', method: 'get', path: '/api/system/backup/list', home: 'PR #22624' },
  { file: 'models/repositories/SystemRepository.ts', method: 'post', path: '/api/system/backup/restore/{p}', home: 'PR #22624' },
  { file: 'models/repositories/SystemRepository.ts', method: 'delete', path: '/api/system/backup/{p}', home: 'PR #22624' },
  // Unresolved dynamic-family calls: the verb or bridge is a variable, so no single route
  // matches. Candidates for typed per-verb calls (#22613).
  { file: 'components/llc/StuckFileCleanupPanel.vue', method: 'post', path: '/api/approval-gates/{p}/{p}', home: '#22613' },
  { file: 'stores/useApprovalGatesStore.ts', method: 'post', path: '/api/approval-gates/{p}/{p}', home: '#22613' },
  { file: 'composables/llc/useCompanyStatusApi.ts', method: 'post', path: '/api/llc/companies/{p}/{p}', home: '#22613' },
  { file: 'views/AdminUsersView.vue', method: 'post', path: '/api/user-management/users/{p}/{p}', home: '#22613' },
  { file: 'components/knowledge/McpResourceBrowser.vue', method: 'get', path: '/api/{p}/mcp/resources', home: '#22613' },
  { file: 'components/knowledge/McpResourceBrowser.vue', method: 'post', path: '/api/{p}/mcp/resources/read', home: '#22613' },
  { file: 'composables/chat/useMcpPrompts.ts', method: 'get', path: '/api/{p}/mcp/prompts', home: '#22613' },
  { file: 'composables/chat/useMcpPrompts.ts', method: 'post', path: '/api/{p}/mcp/prompts/get', home: '#22613' },
]

/** Call sites whose path cannot be resolved statically (variable or helper-built paths). */
const UNRESOLVED_COUNT = 178

function only(modules: Record<string, string>, what: string): string {
  const text = Object.values(modules)[0]
  if (text === undefined) throw new Error(`apiContract: ${what} was not found`)
  return text
}

function relativeSources(): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [key, text] of Object.entries(sourceModules)) out[key.replace(/^(\.\.\/)+/, '')] = text
  return out
}

let report: ContractReport | null = null
function run(): ContractReport {
  report ??= checkApiContract({
    parsers,
    sources: relativeSources(),
    apiTs: { main: only(mainApiTs, 'the main api.ts'), slm: only(slmApiTs, 'the SLM api.ts') },
    routing: mainAppRouting,
    frozen: FROZEN,
    unresolvedCount: UNRESOLVED_COUNT,
    genTypesDir: { main: 'autobot-frontend', slm: 'autobot-slm-frontend' },
  })
  return report
}

describe('api contract (autobot-frontend)', () => {
  it('collects the source files', () => {
    expect(Object.keys(relativeSources()).length).toBeGreaterThan(500)
  })

  it('every call names a route and method that api.ts declares', { timeout: 120_000 }, () => {
    const result = run()
    expect(result.checked).toBeGreaterThan(500)
    expect(result.failures, result.failures.join('\n')).toEqual([])
  })

  describe('planted samples', () => {
    it.each(PLANTED_SAMPLES)('$name', (sample) => {
      expect(outcomeOf(parsers, sample)).toBe(sample.expect)
    })
  })
})
