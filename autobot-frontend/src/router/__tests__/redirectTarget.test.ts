// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// GH#13996: the `?redirect=` allowlist. Widening it to `/automation` must not
// widen it to anything off-site.

import { describe, it, expect } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { MAX_RETURN_ADDRESS_LENGTH, loginRoute, loginUrl, safeRedirectTarget, safeReturnTarget } from '../redirectTarget'

const page = { render: () => null }
const router = createRouter({
  history: createMemoryHistory(),
  routes: [
    ...['/', '/login', '/chat', '/settings/:tab?', '/llc/companies/:companyId/backlog', '/shared/:token'],
    '/preferences/oauth/callback',
    '/:pathMatch(.*)*',
  ].map((path) => ({ path, component: page })),
})

describe('safeRedirectTarget accepts in-app destinations (#13996)', () => {
  it.each([
    '/automation',
    '/automation/canvas',
    '/automation/browser-automation/sessions',
    '/automation?workflow=wf-1',
    '/automation#step-3',
    '/llc',
    '/llc/companies/c1/backlog',
  ])('accepts %s', (path) => {
    expect(safeRedirectTarget(path)).toBe(path)
  })
})

describe('safeRedirectTarget rejects everything else (#13996)', () => {
  it.each([
    ['an absolute http URL', 'https://evil.example/automation'],
    ['a protocol-relative URL', '//evil.example/automation'],
    ['a backslash-escaped host', '/\\evil.example'],
    ['a javascript: URL', 'javascript:alert(1)'],
    ['a data: URL', 'data:text/html,<script>x</script>'],
    ['a relative path', 'automation/canvas'],
    ['a prefix look-alike', '/automation-evil.example'],
    ['another prefix look-alike', '/llcx/companies'],
    ['a path outside the allowlist', '/settings'],
    ['a tab-obfuscated protocol-relative URL', '/\t/evil.example'],
    ['a newline-obfuscated URL', '/automation\n//evil.example'],
    ['an empty string', ''],
    // Traversal: these all pass a naive prefix check, and the browser collapses
    // the dot segments on pushState, so the user lands outside the allow-list.
    // Not an origin escape — a path-absolute string cannot change the host —
    // but it breaks the prefix invariant this module exists to enforce.
    ['a traversal escape from the allowlist', '/automation/../../evil.example'],
    ['a percent-encoded traversal', '/automation/%2e%2e/%2e%2e/evil'],
    ['a traversal with a doubled slash', '/automation/..//evil.example'],
    ['a traversal mixing a backslash', '/llc/../\\/evil.example'],
    ['a single-dot segment', '/llc/./companies'],
  ])('rejects %s', (_label, raw) => {
    expect(safeRedirectTarget(raw)).toBeNull()
  })

  it.each([
    ['undefined', undefined],
    ['null', null],
    ['a repeated query param', ['/automation', 'https://evil.example']],
  ])('rejects %s', (_label, raw) => {
    expect(safeRedirectTarget(raw)).toBeNull()
  })
})

describe('safeReturnTarget: where a person is taken after signing in (#14080)', () => {
  it.each([
    '/chat',
    '/chat?view=list#message-3',
    '/settings/general',
    '/llc/companies/c%201/backlog?tab=done',
  ])('accepts %s', (address) => {
    expect(safeReturnTarget(address, router)).toBe(address)
  })

  it.each([
    ['nothing', undefined],
    ['a repeated query param', ['/chat', '/chat']],
    ['an absolute URL', 'https://evil.example/chat'],
    ['a scheme', 'javascript:alert(1)'],
    ['a scheme-relative URL', '//evil.example/chat'],
    ['a backslash host', '/\\evil.example'],
    ['a backslash further in', '/settings\\..\\chat'],
    ['a relative path', 'chat'],
    ['a tab-obfuscated host', '/\t/evil.example'],
    ['a dot segment', '/settings/../chat'],
    ['an encoded dot segment', '/settings/%2e%2e'],
    ['a half-encoded dot segment', '/settings/.%2E'],
    ['an encoded slash', '/%2F%2Fevil.example'],
    ['a twice-encoded slash', '/settings/%252F%252Fevil.example'],
    ['an encoded backslash', '/%5Cevil.example'],
    ['an encoded line break', '/settings/%0a'],
    ['a page that is no route of the app', '/nowhere'],
    ['the root, which only leads on', '/'],
    ['the root with a query', '/?tab=a'],
    ['the login page', '/login'],
    ['the login page in another spelling', '/LOGIN/?redirect=%2Fchat'],
    ['the provider sign-in callback', '/preferences/oauth/callback?code=c&state=s'],
    ['a shared conversation', '/shared/abc'],
  ])('rejects %s', (_label, raw) => {
    expect(safeReturnTarget(raw, router)).toBeNull()
  })
})

describe('nothing secret travels in the login address (#14080)', () => {
  it.each([
    ['/chat?token=x', '/chat'],
    ['/chat?tab=a&access_token=x', '/chat'],
    ['/chat?api_key=x#top', '/chat'],
    ['/chat#access_token=x&expires=1', '/chat'],
    ['/chat?code=x&state=y', '/chat'],
    ['/chat?tab=a#step-3', '/chat?tab=a#step-3'],
  ])('keeps of %s only %s', (from, kept) => {
    expect(loginRoute({ fullPath: from, redirectedFrom: undefined })).toEqual({ name: 'login', query: { redirect: kept } })
  })

  it('names no page for a shared conversation, whose path is the secret', () => {
    expect(loginRoute({ fullPath: '/shared/abc', redirectedFrom: undefined })).toEqual({ name: 'login' })
    expect(loginUrl({ pathname: '/shared/abc', search: '', hash: '' })).toBe('/login')
  })

  it('carries path, query and hash through a full page load', () => {
    expect(loginUrl({ pathname: '/chat', search: '?view=list', hash: '#m3' })).toBe(
      '/login?redirect=%2Fchat%3Fview%3Dlist%23m3',
    )
  })
})

describe('a return address that says nothing or too much (#14080)', () => {
  const homeFromRoot = { fullPath: '/home', redirectedFrom: { path: '/' } as never }

  it('names no page for a visit that the root led to /home', () => {
    expect(loginRoute(homeFromRoot)).toEqual({ name: 'login' })
    expect(loginUrl({ pathname: '/', search: '', hash: '' })).toBe('/login')
  })

  it('keeps a /home that was asked for itself', () => {
    expect(loginRoute({ fullPath: '/home', redirectedFrom: undefined })).toEqual({
      name: 'login',
      query: { redirect: '/home' },
    })
  })

  it('drops the query and hash of an address above the cap', () => {
    const long = `/chat?q=${'x'.repeat(MAX_RETURN_ADDRESS_LENGTH)}#m`
    expect(loginUrl({ pathname: '/chat', search: long.slice(5, -2), hash: '#m' })).toBe('/login?redirect=%2Fchat')
    expect(safeReturnTarget(long, router)).toBe('/chat')
  })
})
