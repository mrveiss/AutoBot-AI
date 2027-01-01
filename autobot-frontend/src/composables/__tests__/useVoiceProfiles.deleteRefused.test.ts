// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * A voice delete the backend refuses because a synthesis holds the voice (409 `voice.in_use`, #23315) shows a
 * translated "in use, retry" key and keeps the voice selected; any other failure keeps the raw error (#23369).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { HttpError } from '@autobot/ui'

const { del, post, loadOutcome } = vi.hoisted(() => ({
  del: vi.fn(),
  post: vi.fn(),
  loadOutcome: vi.fn(async () => 'ok'),
}))

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ delete: del, post }) }))
vi.mock('@/composables/api/useFetchEndpoint', () => ({
  useFetchEndpoint: () => ({ loadOutcome, load: vi.fn(async () => undefined) }),
}))
// Only getApiBase is replaced: the real module stays, because the composable's import chain
// (usePreferences → ApiClient → AppConfig → constants/network) calls its getConfig at load.
vi.mock('@/config/ssot-config', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/config/ssot-config')>()),
  getApiBase: () => '/api',
}))
// The voice list is stamped with the sign-in, which is otherwise read from a store (#24543).
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', 't'] }))

// Imported once, not per test: a module reset would load a second `@autobot/ui`, and `isHttpError`'s instanceof
// would then not recognise the HttpError the test throws. Each delete clears the module's errors first.
async function profiles() {
  const mod = await import('@/composables/useVoiceProfiles')
  return { mod, p: mod.useVoiceProfiles() }
}

describe('deleteVoice refused while a synthesis holds the voice', () => {
  beforeEach(() => {
    del.mockReset()
    loadOutcome.mockClear()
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
    expect(loadOutcome).not.toHaveBeenCalled() // the list is left as it is: the voice stays listed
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

  it.each([
    ['voice.speech_not_configured', 503, 'voice.speechNotConfigured'],
    ['voice.provider_cannot', 422, 'voice.errors.providerCannot'],
  ])('words the refusal %s of creating and deleting a voice (#23066)', async (code, status, key) => {
    const { p } = await profiles()
    const refusal = new HttpError(status, 'Refused', { detail: { code } })
    del.mockRejectedValueOnce(refusal)
    post.mockRejectedValueOnce(refusal)

    expect(await p.deleteVoice('custom-1')).toBe(false)
    expect([p.errorKey.value, p.error.value]).toEqual([key, null])

    expect(await p.createVoice('Ada', new Blob(['x']), 'a.wav', { self: true })).toBe(false)
    expect([p.errorKey.value, p.error.value]).toEqual([key, null])
  })

  it('every locale carries the in-use message', () => {
    const locales = import.meta.glob('@/i18n/locales/*.json', { eager: true, import: 'default' })
    expect(Object.keys(locales).length).toBeGreaterThan(0)
    for (const [path, messages] of Object.entries(locales)) {
      const text = (messages as { voice?: { errors?: { inUse?: unknown } } }).voice?.errors?.inUse
      expect(typeof text === 'string' && text.length > 0, path).toBe(true)
    }
  })

  it('a failure landing after the in-use refusal replaces it instead of hiding behind it', async () => {
    // Overlapping: the first delete is still in flight when the second is refused, and fails after it.
    // Each delete clears the errors only when it starts, so only the failure writer can drop the stale key.
    const { mod, p } = await profiles()
    let failFirst!: (e: unknown) => void
    del.mockImplementationOnce(() => new Promise((_resolve, reject) => { failFirst = reject }))
    del.mockRejectedValueOnce(new HttpError(409, 'Conflict', { detail: { code: mod.VOICE_IN_USE_CODE } }))
    const first = p.deleteVoice('custom-1')
    await p.deleteVoice('custom-2')
    expect(p.errorKey.value).toBe('voice.errors.inUse')
    failFirst(new HttpError(500, 'boom'))
    await first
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
