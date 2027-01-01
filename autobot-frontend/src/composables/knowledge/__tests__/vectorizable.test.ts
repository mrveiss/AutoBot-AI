// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// The one vectorize rule (#22332): `pending` is not yet vectorized, so it is vectorizable.
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { isVectorizable, vectorizableIds } from '../vectorizable'
import TreeNodeComponent from '@/components/knowledge/TreeNodeComponent.vue'

const i18n = createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false, messages: { en: {} } })

describe('isVectorizable', () => {
  it.each([
    ['pending', true],
    ['failed', true],
    ['unknown', true],
    [undefined, true],
    ['vectorized', false],
  ] as const)('%s -> %s', (status, expected) => {
    expect(isVectorizable(status)).toBe(expected)
  })

  it('keeps ids that are unrecorded or not vectorized', () => {
    const states = new Map([['a', { status: 'vectorized' as const }], ['b', { status: 'pending' as const }]])
    expect(vectorizableIds(['a', 'b', 'c'], states)).toEqual(['b', 'c'])
  })
})

describe('the button follows the same rule', () => {
  it('the tree row offers Vectorize for pending, not for vectorized, and not to a non-admin', () => {
    const node = { id: 'd', name: 'a.md', type: 'file' as const, path: '/a.md' }
    const row = (status: 'pending' | 'vectorized', mayVectorize = true) =>
      mount(TreeNodeComponent, {
        props: {
          node,
          expandedNodes: new Set<string>(),
          selectedDocuments: new Set<string>(),
          vectorizationStates: new Map([['d', { documentId: 'd', status }]]),
          mayVectorize,
        },
        global: { plugins: [i18n], stubs: { Icon: true, VectorizationStatusBadge: true } },
      })
    expect(row('pending').find('.vectorize-btn').exists()).toBe(true)
    expect(row('vectorized').find('.vectorize-btn').exists()).toBe(false)
    expect(row('pending', false).find('.vectorize-btn').exists()).toBe(false)
  })
})
