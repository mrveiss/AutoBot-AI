// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Planted samples for the API-contract guard (#22613, AC3).
 *
 * Synthetic snippets run through the SAME extractor and matcher as the real sources: a
 * correct call must pass and each class of drift must be detected. A guard that cannot
 * fail on a planted defect proves nothing about the real tree.
 */

import { extractCalls } from './apiContractExtract'
import { matchCall, parseRouteTable } from './apiContractRoutes'
import type { Parsers } from './apiContractTypes'

function route(path: string, methods: string[]): string {
  const lines = ['get', 'put', 'post', 'delete', 'options', 'head', 'patch', 'trace'].map((m) =>
    methods.includes(m) ? `        ${m}: operations["op_${m}"];` : `        ${m}?: never;`,
  )
  return [`    "${path}": {`, '        parameters: {', '            query?: never;', '        };', ...lines, '    };'].join('\n')
}

/** A tiny generated-api.ts fixture in the exact shape openapi-typescript writes. */
export const SAMPLE_API_TS = [
  'export interface paths {',
  route('/api/widgets', ['get', 'post']),
  route('/api/widgets/{widget_id}', ['get', 'delete']),
  route('/api/things/status', ['get']),
  '}',
  'export type webhooks = Record<string, never>;',
].join('\n')

export interface PlantedSample {
  name: string
  /** File name; `.vue` exercises the SFC path. */
  file: string
  source: string
  /** `ok`, a failure reason, or `unresolved`. */
  expect: 'ok' | 'no-route' | 'wrong-method' | 'unresolved'
}

export const PLANTED_SAMPLES: PlantedSample[] = [
  { name: 'correct call passes', file: 'a.ts', source: "api.get('/api/widgets')", expect: 'ok' },
  { name: 'non-existent route is detected', file: 'a.ts', source: "api.get('/api/gadgets')", expect: 'no-route' },
  { name: 'wrong method is detected', file: 'a.ts', source: "api.delete('/api/widgets')", expect: 'wrong-method' },
  { name: '{p} placeholder never matches a literal segment', file: 'a.ts', source: 'api.get(`/api/things/${id}`)', expect: 'no-route' },
  { name: '{p} placeholder matches a route parameter', file: 'a.ts', source: 'api.get(`/api/widgets/${id}`)', expect: 'ok' },
  { name: 'a literal segment matches a route parameter', file: 'a.ts', source: "api.get('/api/widgets/7')", expect: 'ok' },
  { name: 'base helper and template literal resolve', file: 'a.ts', source: 'api.post(`${getApiBase()}/widgets`, body)', expect: 'ok' },
  { name: 'same-file const and + concatenation resolve', file: 'a.ts', source: "const BASE = '/api/widgets'\napi.delete(BASE + '/' + id)", expect: 'ok' },
  { name: 'typed call key with a wrong method is detected', file: 'a.ts', source: "apiClient.call('post', '/api/widgets/{widget_id}')", expect: 'wrong-method' },
  { name: 'method option of rawRequest is read', file: 'a.ts', source: "apiClient.rawRequest('/api/widgets', { method: 'DELETE' })", expect: 'wrong-method' },
  { name: 'fetch method option is read', file: 'a.ts', source: "fetch('/api/widgets', { method: 'POST' })", expect: 'ok' },
  { name: 'a call inside a .vue script block is found', file: 'A.vue', source: "<template><div /></template>\n<script setup lang=\"ts\">\napi.get('/api/gadgets')\n</script>", expect: 'no-route' },
  { name: 'a path in a comment is not a call', file: 'a.ts', source: "// api.get('/api/gadgets')\n/** api.get('/api/gadgets') */", expect: 'ok' },
  { name: 'a variable path is counted as unresolved', file: 'a.ts', source: 'api.get(somePath)', expect: 'unresolved' },
  { name: 'a glued span is counted as unresolved', file: 'a.ts', source: 'api.get(`/api/widgets${suffix}`)', expect: 'unresolved' },
]

/** What the guard says about one planted sample. */
export function outcomeOf(parsers: Parsers, sample: PlantedSample): PlantedSample['expect'] {
  const table = parseRouteTable(SAMPLE_API_TS)
  const { calls, unresolved } = extractCalls(parsers, sample.file, sample.source)
  if (unresolved.length > 0) return 'unresolved'
  for (const call of calls) {
    const result = matchCall(table, call.method, call.path)
    if (!result.ok) return result.reason
  }
  return 'ok'
}
