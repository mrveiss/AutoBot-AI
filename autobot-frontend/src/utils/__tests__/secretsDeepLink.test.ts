// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21909: links into the credentials section of /secrets.
import { describe, expect, it } from 'vitest'
import { queryText, secretsDeepLink } from '../secretsDeepLink'

describe('secretsDeepLink', () => {
  it('reads the vault and the type', () => {
    expect(secretsDeepLink({ vault: 'system' })).toEqual({ vault: 'system', type: undefined })
    expect(secretsDeepLink({ type: 'api_key' })).toEqual({ vault: undefined, type: 'api_key' })
  })

  it('drops a vault it does not know, and takes the first of a repeated parameter', () => {
    expect(secretsDeepLink({ vault: 'nope' }).vault).toBeUndefined()
    expect(secretsDeepLink({ vault: ['chat', 'system'] }).vault).toBe('chat')
    expect(secretsDeepLink({})).toEqual({ vault: undefined, type: undefined })
  })

  it('reads a missing or empty parameter as no text', () => {
    expect([queryText('a'), queryText(null), queryText(undefined), queryText([])]).toEqual(['a', '', '', ''])
  })
})
