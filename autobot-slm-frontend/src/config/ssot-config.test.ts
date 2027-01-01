// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * `getSlmApiBase()` pinning (#15761).
 *
 * `getApiUrl()` in `stores/auth.ts` used to diverge from `getSlmApiBase()` in
 * DEV: it hard-returned `''` regardless of `VITE_API_URL`, while
 * `getSlmApiBase()` honoured it. They agreed only because the SLM `dev`
 * script happens to set no `VITE_API_URL` -- an incidental property of one
 * script, not a guarantee (#13140). `getApiUrl()` is now retired; these tests
 * pin `getSlmApiBase()`'s own resolution so a second resolver cannot silently
 * reintroduce the same divergence without a test noticing.
 */

import { describe, it, expect, afterEach } from 'vitest'
import config, { getServiceUrl, getSlmApiBase } from './ssot-config'

describe('getSlmApiBase (#15761)', () => {
  const originalApiBaseUrl = config.apiBaseUrl

  afterEach(() => {
    config.apiBaseUrl = originalApiBaseUrl
  })

  it('resolves the standalone base when no VITE_API_URL is set', () => {
    config.apiBaseUrl = ''

    expect(getSlmApiBase()).toBe('/api')
  })

  it('resolves the co-located base when VITE_API_URL is set, exactly as it would be with VITE_API_URL=/slm', () => {
    config.apiBaseUrl = '/slm'

    expect(getSlmApiBase()).toBe('/slm/api')
  })

  it('re-reads config.apiBaseUrl on every call, so a later env change is not cached', () => {
    config.apiBaseUrl = ''
    expect(getSlmApiBase()).toBe('/api')

    config.apiBaseUrl = '/slm'
    expect(getSlmApiBase()).toBe('/slm/api')
  })
})

/** Two objects side by side in a list, each with a host from the configuration or typed in: a fleet written down by hand. */
const HOST = String.raw`\{[^{}]*\b(?:ip|host)\s*:\s*(?:config\.vm\.|['"]\w)[^{}]*\}`
const HOST_LIST = new RegExp(String.raw`${HOST}\s*,\s*${HOST}`)

describe('the fleet is not written down in this app (#15231)', () => {
  const sources = import.meta.glob('/src/**/*.{ts,vue}', { eager: true, query: '?raw', import: 'default' }) as Record<
    string,
    string
  >

  it('no source file holds a list of hosts; the node registry is asked instead', () => {
    expect(Object.keys(sources)).toContain('/src/config/ssot-config.ts')
    const found = Object.keys(sources).filter((path) => !path.includes('.test.') && HOST_LIST.test(sources[path]))
    expect(found).toEqual([])
  })

  it('a planted list is seen, and a single host is not one', () => {
    const entry = (name: string) => `{ hostname: '${name}', ip: config.vm.${name} }`
    expect(HOST_LIST.test(`return [\n    ${entry('main')},\n    ${entry('redis')},\n  ]`)).toBe(true)
    expect(HOST_LIST.test(`[{ host: 'node-a' }, { host: 'node-b' }]`)).toBe(true)
    expect(HOST_LIST.test(`const target = ${entry('main')}`)).toBe(false)
  })
})

describe('getServiceUrl (#22153)', () => {
  it('takes https from the TLS flag, not from the port', () => {
    expect(getServiceUrl('node-a', 443)).toBe('http://node-a:443')
    expect(getServiceUrl('node-a', 11434, true)).toBe('https://node-a:11434')
  })

  it('brackets an IPv6 literal once', () => {
    expect(getServiceUrl('::1', 11434)).toBe('http://[::1]:11434')
    expect(getServiceUrl('[::1]', 11434)).toBe('http://[::1]:11434')
  })
})
