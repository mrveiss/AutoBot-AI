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
import { mainAppRouting, type TableRouting } from './apiContract'
import { isDynamicFamily, matchCall, parseRouteTable } from './apiContractRoutes'
import type { Parsers } from './apiContractTypes'

function route(path: string, methods: string[]): string {
  const lines = ['get', 'put', 'post', 'delete', 'options', 'head', 'patch', 'trace'].map((m) =>
    methods.includes(m) ? `        ${m}: operations["op_${m}"];` : `        ${m}?: never;`,
  )
  const head = [`    "${path}": {`, '        parameters: {', '            query?: never;', '        };']
  return [...head, ...lines, '    };'].join('\n')
}

/** A tiny generated-api.ts fixture in the exact shape openapi-typescript writes. */
export const SAMPLE_API_TS = [
  'export interface paths {',
  route('/api/widgets', ['get', 'post']),
  route('/api/widgets/{widget_id}', ['get', 'delete']),
  route('/api/things/status', ['get']),
  route('/api/slm/deployments', ['get']),
  route('/api/verbs/{verb_id}/approve', ['post']),
  route('/api/verbs/{verb_id}/reject', ['post']),
  '}',
  'export type webhooks = Record<string, never>;',
].join('\n')

/** The SLM table of the fixture: it holds no `/api/slm/deployments`. */
export const SAMPLE_SLM_API_TS = ['export interface paths {', route('/api/nodes', ['get']), '}'].join('\n')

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
  { name: 'a main-app call to /api/slm/deployments is checked against the MAIN table', file: 'a.ts', source: "api.get('/api/slm/deployments')", expect: 'ok' },
  { name: 'an SLM-client call is checked against the SLM table', file: 'a.ts', source: "slmClient.get('/api/slm/deployments')", expect: 'no-route' },
  { name: 'a {p} over two literal siblings (verb variable) is counted as unresolved', file: 'a.ts', source: 'api.post(`/api/verbs/${id}/${verb}`, {})', expect: 'unresolved' },
  { name: 'a variable path is counted as unresolved', file: 'a.ts', source: 'api.get(somePath)', expect: 'unresolved' },
  { name: 'a glued span is counted as unresolved', file: 'a.ts', source: 'api.get(`/api/widgets${suffix}`)', expect: 'unresolved' },
  { name: 'a later spread overrides an earlier method (final DELETE is not a POST)', file: 'a.ts', source: "fetch('/api/widgets/7', { method: 'POST', ...{ method: 'DELETE' } })", expect: 'ok' },
  { name: 'a method after a spread stays statically known', file: 'a.ts', source: "fetch('/api/widgets', { ...opts, method: 'DELETE' })", expect: 'wrong-method' },
  { name: 'a Map lookup is not an HTTP call', file: 'a.ts', source: "const cache = new Map()\ncache.get('/missing')", expect: 'ok' },
  { name: 'an unknown method keeps its path: a missing route is detected', file: 'a.ts', source: "apiClient.call(method, '/api/gadgets')", expect: 'no-route' },
  { name: 'an unknown method keeps its path: a valid route passes', file: 'a.ts', source: "apiClient.call(method, '/api/widgets')", expect: 'ok' },
  { name: 'a destructured binding shadows the outer const', file: 'a.ts', source: "const PATH = '/api/gadgets'\nfunction load({ PATH }) { api.get(PATH) }", expect: 'unresolved' },
  { name: 'a typed HEAD call on a GET/POST route is a wrong method', file: 'a.ts', source: "apiClient.call('head', '/api/widgets')", expect: 'wrong-method' },
  { name: 'a direct HEAD call to a missing route is detected', file: 'a.ts', source: "api.head('/api/gadgets')", expect: 'no-route' },
  { name: 'a computed method key is read', file: 'a.ts', source: "fetch('/api/widgets', { ['method']: 'DELETE' })", expect: 'wrong-method' },
  { name: 'a later method overrides an earlier computed one', file: 'a.ts', source: "fetch('/api/widgets', { ['method']: 'DELETE', method: 'POST' })", expect: 'ok' },
  { name: 'an unresolvable computed key leaves the method unknown', file: 'a.ts', source: "fetch('/api/widgets', { [key]: 'DELETE' })", expect: 'ok' },
  { name: 'an inherited property is not a base helper', file: 'a.ts', source: 'fetch(url.toString())', expect: 'unresolved' },
]

/** Samples that only the SLM app's routing decides: they run through `slmAppRouting`. */
export const SLM_PLANTED_SAMPLES: PlantedSample[] = [
  { name: 'a bare call in the SLM app uses the SLM table', file: 'a.ts', source: "api.get('/api/nodes')", expect: 'ok' },
  { name: 'a bare call in the SLM app is not checked against the main table', file: 'a.ts', source: "api.get('/api/widgets')", expect: 'no-route' },
  { name: 'a file with a backend-client marker uses the main table', file: 'a.ts', source: "createAutobotBackendClient()\napi.get('/api/widgets')", expect: 'ok' },
  { name: 'an slm-named client keeps the SLM table despite the marker', file: 'a.ts', source: "createAutobotBackendClient()\nslmClient.get('/api/widgets')", expect: 'no-route' },
]

/** What the guard says about one planted sample; the main spec's routing unless one is passed. */
export function outcomeOf(
  parsers: Parsers,
  sample: PlantedSample,
  routing: TableRouting = mainAppRouting,
): PlantedSample['expect'] {
  const tables = { main: parseRouteTable(SAMPLE_API_TS), slm: parseRouteTable(SAMPLE_SLM_API_TS) }
  const { calls, unresolved } = extractCalls(parsers, sample.file, sample.source)
  if (unresolved.length > 0) return 'unresolved'
  for (const call of calls) {
    const table = tables[routing(call, sample.source)]
    const result = matchCall(table, call.method, call.path)
    if (result.ok) continue
    if (result.reason === 'no-route' && isDynamicFamily(table, call.path)) return 'unresolved'
    return result.reason
  }
  return 'ok'
}
