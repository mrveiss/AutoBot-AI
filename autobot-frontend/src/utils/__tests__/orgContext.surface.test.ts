// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23167: the selected company rides a request only on the Company OS surface (/llc/..., incl. every CEO chat),
// never on the personal /chat; both senders (fetchWithAuth, ApiClient) follow the one rule in orgContext.
import { navigateTo } from '@/test/utils/navigate'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '@/utils/ApiClient'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { applyOrgHeader, getRequestCompanyId, isCompanySurface, orgScope } from '@/utils/orgContext'

const COMPANY = '11111111-1111-4111-8111-111111111111'
const go = (path: string) => navigateTo(path)

describe('isCompanySurface', () => {
  it.each([
    ['/llc/dashboard', true],
    ['/llc/companies/c1/ceo-chat', true],
    ['/llc', true],
    ['/chat', false],
    ['/chat/abc', false],
    ['/llcish', false],
    ['/automation', false],
  ])('%s -> %s', (path, expected) => expect(isCompanySurface(path)).toBe(expected))
})

describe('the company header (#23167)', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  beforeEach(() => {
    localStorage.clear()
    localStorage.setItem('autobot-llc-company', JSON.stringify({ selectedCompanyId: COMPANY }))
    fetchMock = vi.fn(async () => new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)
  })
  afterEach(() => vi.unstubAllGlobals())

  it.each(['/llc/dashboard', '/llc/companies/c1/ceo-chat'])('fetchWithAuth sends it on %s', async (path) => {
    go(path)
    await fetchWithAuth('/api/x')
    expect((fetchMock.mock.calls[0][1].headers as Headers).get('X-Organization-Id')).toBe(COMPANY)
  })

  it('fetchWithAuth sends none on /chat', async () => {
    go('/chat')
    await fetchWithAuth('/api/x')
    expect((fetchMock.mock.calls[0][1].headers as Headers).has('X-Organization-Id')).toBe(false)
  })

  it('ApiClient sends it on the CEO chat and none on /chat', async () => {
    go('/llc/companies/c1/ceo-chat')
    await new ApiClient().get('/x')
    expect(fetchMock.mock.calls[0][1].headers['X-Organization-Id']).toBe(COMPANY)
    go('/chat')
    await new ApiClient().get('/y')
    expect(fetchMock.mock.calls[1][1].headers['X-Organization-Id']).toBeUndefined()
  })

  it('a caller that names a company on purpose still sends it on /chat (the Company OS list of a CEO chat)', async () => {
    go('/chat')
    await new ApiClient().get('/z', orgScope('named'))
    expect(fetchMock.mock.calls[0][1].headers['X-Organization-Id']).toBe('named')
    const headers = new Headers(orgScope('named').headers)
    applyOrgHeader(headers)
    expect(headers.get('X-Organization-Id')).toBe('named')
  })

  it('getRequestCompanyId is empty off the Company OS surface', () => {
    go('/chat')
    expect(getRequestCompanyId()).toBe('')
    go('/llc/goals')
    expect(getRequestCompanyId()).toBe(COMPANY)
  })
})
