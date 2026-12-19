// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * A voice delete the backend refuses because a synthesis holds the voice (409 `voice.in_use`, #23315) shows a
 * translated "in use, retry" key and keeps the voice selected; any other failure keeps the raw error (#23369).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { HttpError } from '@autobot/ui'

const { del } = vi.hoisted(() => ({ del: vi.fn() }))

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ delete: del }) }))
vi.mock('@/composables/api/useFetchEndpoint', () => ({
  useFetchEndpoint: () => ({ loadOutcome: vi.fn(async () => 'ok'), load: vi.fn(async () => undefined) }),
}))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api' }))

// Imported once, not per test: a module reset would load a second `@autobot/ui`, and `isHttpError`'s instanceof
// would then not recognise the HttpError the test throws. Each delete clears the module's errors first.
async function profiles() {
  const mod = await import('@/composables/useVoiceProfiles')
  return { mod, p: mod.useVoiceProfiles() }
}

describe('deleteVoice refused while a synthesis holds the voice', () => {
  beforeEach(() => {
    del.mockReset()
    localStorage.clear()
  })

  it('sets the in-use key, not the raw error, and keeps the voice selected', async () => {
    const { mod, p } = await profiles()
    p.selectVoice('custom-1')
    const refusal = { detail: { code: mod.VOICE_IN_USE_CODE, message: 'The voice is in use by a synthesis' } }
    del.mockRejectedValueOnce(new HttpError(409, 'Conflict', refusal))

    expect(await p.deleteVoice('custom-1')).toBe(false)
    expect(p.errorKey.value).toBe('voice.errors.inUse')
    expect(p.error.value).toBeNull()
    expect(p.selectedVoiceId.value).toBe('custom-1')
  })

  it('keeps the raw error for any other failure, an uncoded 409 included', async () => {
    const { p } = await profiles()
    del.mockRejectedValueOnce(new HttpError(409, 'Conflict', { detail: 'something else' }))
    expect(await p.deleteVoice('custom-1')).toBe(false)
    expect(p.errorKey.value).toBeNull()
    expect(p.error.value).toContain('HTTP 409')

    del.mockRejectedValueOnce(new HttpError(500, 'boom'))
    await p.deleteVoice('custom-1')
    expect(p.errorKey.value).toBeNull()
    expect(p.error.value).toContain('HTTP 500')
  })

  it('a retry that succeeds clears the in-use key', async () => {
    const { mod, p } = await profiles()
    del.mockRejectedValueOnce(new HttpError(409, 'Conflict', { detail: { code: mod.VOICE_IN_USE_CODE } }))
    await p.deleteVoice('custom-1')
    del.mockResolvedValueOnce({})
    expect(await p.deleteVoice('custom-1')).toBe(true)
    expect(p.errorKey.value).toBeNull()
  })
})
