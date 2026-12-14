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
  route('/api/fleet-rollouts', ['get']),
  route('/api/verbs/{verb_id}/approve', ['post']),
  route('/api/verbs/{verb_id}/reject', ['post']),
  route('/api/sample-rollouts/{rollout_id}', ['get']),
  route('/api/sample-rollouts/plans/{plan_id}', ['get']),
  route('/api/sample-rollouts/waves/{wave_id}', ['get']),
  route('/api/sample-threads/sessions/{session_id}', ['get']),
  route('/api/sample-threads/shared/{share_id}/export', ['get']),
  route('/api/sample-threads/archive/{archive_id}/export', ['get']),
  '}',
  'export type webhooks = Record<string, never>;',
].join('\n')

/** The SLM table of the fixture: it holds no `/api/fleet-rollouts`. */
export const SAMPLE_SLM_API_TS = ['export interface paths {', route('/api/sample-nodes', ['get']), '}'].join('\n')

export interface PlantedSample {
  name: string
  /** File name; `.vue` exercises the SFC path. */
  file: string
  source: string
  /** `ok`, a failure reason, or `unresolved`. */
  expect: 'ok' | 'no-route' | 'wrong-method' | 'unresolved'
}

/** One planted sample; `file` defaults to a plain `.ts` source. */
function sample(
  name: string,
  source: string,
  expect: PlantedSample['expect'],
  file = 'a.ts',
): PlantedSample {
  return { name, file, source, expect }
}

export const PLANTED_SAMPLES: PlantedSample[] = [
  sample('correct call passes', "api.get('/api/widgets')", 'ok'),
  sample('non-existent route is detected', "api.get('/api/gadgets')", 'no-route'),
  sample('wrong method is detected', "api.delete('/api/widgets')", 'wrong-method'),
  sample(
    '{p} placeholder never matches a literal segment',
    'api.get(`/api/things/${id}`)',
    'no-route',
  ),
  sample('{p} placeholder matches a route parameter', 'api.get(`/api/widgets/${id}`)', 'ok'),
  sample('a literal segment matches a route parameter', "api.get('/api/widgets/7')", 'ok'),
  sample(
    'base helper and template literal resolve',
    'api.post(`${getApiBase()}/widgets`, body)',
    'ok',
  ),
  sample(
    'same-file const and + concatenation resolve',
    "const BASE = '/api/widgets'\napi.delete(BASE + '/' + id)",
    'ok',
  ),
  sample(
    'typed call key with a wrong method is detected',
    "apiClient.call('post', '/api/widgets/{widget_id}')",
    'wrong-method',
  ),
  sample(
    'method option of rawRequest is read',
    "apiClient.rawRequest('/api/widgets', { method: 'DELETE' })",
    'wrong-method',
  ),
  sample('fetch method option is read', "fetch('/api/widgets', { method: 'POST' })", 'ok'),
  sample(
    'a call inside a .vue script block is found',
    "<template><div /></template>\n<script setup lang=\"ts\">\napi.get('/api/gadgets')\n</script>",
    'no-route',
    'A.vue',
  ),
  sample(
    'a path in a comment is not a call',
    "// api.get('/api/gadgets')\n/** api.get('/api/gadgets') */",
    'ok',
  ),
  sample(
    'a main-app call to /api/fleet-rollouts is checked against the MAIN table',
    "api.get('/api/fleet-rollouts')",
    'ok',
  ),
  sample(
    'an SLM-client call is checked against the SLM table',
    "slmClient.get('/api/fleet-rollouts')",
    'no-route',
  ),
  sample(
    'a {p} over two literal siblings (verb variable) is counted as unresolved',
    'api.post(`/api/verbs/${id}/${verb}`, {})',
    'unresolved',
  ),
  sample(
    'route parameters do not manufacture siblings: an unserved action under a param stays a no-route',
    'api.post(`/api/sample-rollouts/${id}/abort`, {})',
    'no-route',
  ),
  sample('a variable path is counted as unresolved', 'api.get(somePath)', 'unresolved'),
  sample('a glued span is counted as unresolved', 'api.get(`/api/widgets${suffix}`)', 'unresolved'),
  sample(
    'a later spread overrides an earlier method (final DELETE is not a POST)',
    "fetch('/api/widgets/7', { method: 'POST', ...{ method: 'DELETE' } })",
    'ok',
  ),
  sample(
    'a method after a spread stays statically known',
    "fetch('/api/widgets', { ...opts, method: 'DELETE' })",
    'wrong-method',
  ),
  sample(
    'a Map lookup is not an HTTP call',
    "const cache = new Map()\ncache.get('/missing')",
    'ok',
  ),
  sample(
    'an unknown method keeps its path: a missing route is detected',
    "apiClient.call(method, '/api/gadgets')",
    'no-route',
  ),
  sample(
    'an unknown method keeps its path: a valid route passes',
    "apiClient.call(method, '/api/widgets')",
    'ok',
  ),
  sample(
    'a destructured binding shadows the outer const',
    "const PATH = '/api/gadgets'\nfunction load({ PATH }) { api.get(PATH) }",
    'unresolved',
  ),
  sample(
    'a typed HEAD call on a GET/POST route is a wrong method',
    "apiClient.call('head', '/api/widgets')",
    'wrong-method',
  ),
  sample(
    'a direct HEAD call to a missing route is detected',
    "api.head('/api/gadgets')",
    'no-route',
  ),
  sample(
    'a computed method key is read',
    "fetch('/api/widgets', { ['method']: 'DELETE' })",
    'wrong-method',
  ),
  sample(
    'a later method overrides an earlier computed one',
    "fetch('/api/widgets', { ['method']: 'DELETE', method: 'POST' })",
    'ok',
  ),
  sample(
    'an unresolvable computed key leaves the method unknown',
    "fetch('/api/verbs/1/approve', { [key]: 'POST' })",
    'ok',
  ),
  sample('an inherited property is not a base helper', 'fetch(url.toString())', 'unresolved'),
  sample('a fetchApi wrapper call is checked', 'this.fetchApi(`${getApiBase()}/gadgets`, { timeout: 5 })', 'no-route'),
  sample('callRaw to a missing route is detected', "apiClient.callRaw('get', '/api/gadgets')", 'no-route'),
  sample(
    'callRaw with a wrong method is detected',
    "apiClient.callRaw('post', '/api/widgets/{widget_id}')",
    'wrong-method',
  ),
  sample(
    'a method accessor leaves the method unknown (not the default GET)',
    "fetch('/api/verbs/1/approve', { get method() { return 'POST' } })",
    'ok',
  ),
  sample('a statically named element-access call is checked', "api['get']('/api/gadgets')", 'no-route'),
  sample(
    'a const of the normal script block resolves inside <script setup>',
    [
      '<script lang="ts">',
      "const PATH = '/api/gadgets'",
      '</script>',
      '<script setup lang="ts">',
      'api.get(PATH)',
      '</script>',
    ].join('\n'),
    'no-route',
    'A.vue',
  ),
  sample(
    'a multi-id call whose holes sit on unrelated routes stays a no-route (no loose siblings)',
    'api.get(`/api/sample-threads/${a}/${b}/${c}`)',
    'no-route',
  ),
]

/** Samples that only the SLM app's routing decides: they run through `slmAppRouting`. */
export const SLM_PLANTED_SAMPLES: PlantedSample[] = [
  sample('a bare call in the SLM app uses the SLM table', "api.get('/api/sample-nodes')", 'ok'),
  sample(
    'a bare call in the SLM app is not checked against the main table',
    "api.get('/api/widgets')",
    'no-route',
  ),
  sample(
    'a file with a backend-client marker uses the main table',
    "createAutobotBackendClient()\napi.get('/api/widgets')",
    'ok',
  ),
  sample(
    'an slm-named client keeps the SLM table despite the marker',
    "createAutobotBackendClient()\nslmClient.get('/api/widgets')",
    'no-route',
  ),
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
