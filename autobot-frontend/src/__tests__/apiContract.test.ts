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

import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { resolve } from 'node:path'
import ts from 'typescript'
import { describe, expect, it } from 'vitest'
import {
  checkApiContract,
  mainAppRouting,
  type ContractReport,
  type FrozenEntry,
  type Parsers,
} from '../../../libs/autobot-ui/src/testing/apiContract'
import { PLANTED_SAMPLES, outcomeOf } from '../../../libs/autobot-ui/src/testing/apiContractSamples'

// Node resolution, not Vite's: this app aliases the bare `vue` specifier to its bundler build, which would
// rewrite `vue/compiler-sfc` into a path that does not exist.
const { parse } = createRequire(import.meta.url)('vue/compiler-sfc') as typeof import('vue/compiler-sfc')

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
const mainApiTs = import.meta.glob('../types/generated/api.ts', {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>
// The SLM app's api.ts sits outside this app's Vite fs.allow, so `?raw` is denied: read it from disk,
// resolved relative to this file (no absolute path).
const slmApiTs = readFileSync(
  resolve(__dirname, '../../../autobot-slm-frontend/src/types/generated/api.ts'),
  'utf-8',
)

/** Calls waiting on a backend route or an owner decision. Shrink-only: a stale entry fails. */
const FROZEN: FrozenEntry[] = [
  {
    file: 'composables/useBrowserAutomation.ts',
    method: 'post',
    path: '/api/browser/launch',
    home: '#18747',
  },
  {
    file: 'composables/useBrowserAutomation.ts',
    method: 'post',
    path: '/api/browser/type',
    home: '#18747',
  },
  {
    file: 'composables/useBrowserAutomation.ts',
    method: 'post',
    path: '/api/browser/execute',
    home: '#18747',
  },
  {
    file: 'composables/useBrowserAutomation.ts',
    method: 'post',
    path: '/api/browser/automation/run',
    home: '#18747',
  },
  {
    file: 'composables/useCodeIntelligence.ts',
    method: 'get',
    path: '/api/code-intelligence/history',
    home: '#18748',
  },
  {
    file: 'composables/useCodeIntelligence.ts',
    method: 'get',
    path: '/api/code-intelligence/analysis/{p}',
    home: '#18751',
  },
  {
    file: 'composables/useCodeIntelligence.ts',
    method: 'get',
    path: '/api/code-intelligence/trends',
    home: '#18751',
  },
  {
    file: 'composables/useCodeIntelligence.ts',
    method: 'post',
    path: '/api/code-intelligence/compare',
    home: '#18751',
  },
  {
    file: 'composables/useCodeIntelligence.ts',
    method: 'delete',
    path: '/api/code-intelligence/analysis/{p}',
    home: '#18751',
  },
  {
    file: 'composables/useCodeIntelligence.ts',
    method: 'post',
    path: '/api/code-intelligence/batch-analyze',
    home: '#18751',
  },
  {
    file: 'components/knowledge/KnowledgeResearchPanel.vue',
    method: 'post',
    path: '/api/knowledge/verification/approve',
    home: '#12419',
  },
  {
    file: 'composables/useBatchProcessing.ts',
    method: 'post',
    path: '/api/batch-jobs/{p}/cancel',
    home: '#18751',
  },
  {
    file: 'models/repositories/KnowledgeRepository.ts',
    method: 'get',
    path: '/api/knowledge_base/documents/{p}/similar',
    home: '#18751',
  },
]

/** Call sites whose path cannot be resolved statically (variable or helper-built paths),
 * plus dynamic-family calls (a verb, action or bridge held in a variable: `{p}` over literal siblings). */
// 186 less 1: batch-jobs cancel is no longer a dynamic family (#22613); it resolves to the served
// POST /api/batch-jobs/{id}/cancel (#18751), so the screen's Cancel adds no unresolved site.
const UNRESOLVED_COUNT = 185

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
    apiTs: { main: only(mainApiTs, 'the main api.ts'), slm: slmApiTs },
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
