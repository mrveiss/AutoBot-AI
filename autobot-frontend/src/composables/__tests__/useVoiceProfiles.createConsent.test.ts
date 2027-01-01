// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Creating a cloned voice sends the speaker's consent attestation; the backend's 400 `voice.consent_required`
 * shows a translated key, any other failure keeps the raw error (#23316).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { HttpError } from '@autobot/ui'

const { post, loadOutcome } = vi.hoisted(() => ({ post: vi.fn(), loadOutcome: vi.fn(async () => 'ok') }))

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ post }) }))
vi.mock('@/composables/api/useFetchEndpoint', () => ({
  useFetchEndpoint: () => ({ loadOutcome, load: vi.fn(async () => undefined) }),
}))
// Only getApiBase is replaced: the composable's import chain calls the real module's getConfig at load.
vi.mock('@/config/ssot-config', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/config/ssot-config')>()),
  getApiBase: () => '/api',
}))
// The voice list is stamped with the sign-in, which is otherwise read from a store (#24543).
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', 't'] }))

// Imported once: a module reset would load a second `@autobot/ui`, and `isHttpError` would miss the test's error.
async function profiles() {
  const mod = await import('@/composables/useVoiceProfiles')
  return { mod, p: mod.useVoiceProfiles() }
}

function sent(): FormData {
  return post.mock.calls[0][1] as FormData
}

describe('createVoice attests the speaker’s consent', () => {
  beforeEach(() => {
    post.mockReset()
    post.mockResolvedValue({})
  })

  it('sends a self-clone attestation without a speaker name', async () => {
    const { p } = await profiles()
    expect(await p.createVoice('Mine', new Blob(['x']), 'ref.wav', { self: true })).toBe(true)
    expect(post.mock.calls[0][0]).toBe('/api/voice/voices/create')
    expect(sent().get('consent_self')).toBe('true')
    expect(sent().has('consent_speaker')).toBe(false)
  })

  it('sends the named speaker who agreed', async () => {
    const { p } = await profiles()
    await p.createVoice('Anna', new Blob(['x']), 'ref.wav', { self: false, speaker: 'Anna Bērziņa' })
    expect(sent().get('consent_self')).toBe('false')
    expect(sent().get('consent_speaker')).toBe('Anna Bērziņa')
  })

  it('shows the consent key for the backend’s coded refusal, and the raw error otherwise', async () => {
    const { mod, p } = await profiles()
    post.mockRejectedValueOnce(
      new HttpError(400, 'Bad Request', { detail: { code: mod.VOICE_CONSENT_REQUIRED_CODE, message: 'no consent' } }),
    )
    expect(await p.createVoice('Anna', new Blob(['x']), 'ref.wav', { self: false, speaker: '' })).toBe(false)
    expect(p.errorKey.value).toBe('voice.errors.consentRequired')
    expect(p.error.value).toBeNull()

    post.mockRejectedValueOnce(new HttpError(400, 'Bad Request', { detail: 'something else' }))
    await p.createVoice('Anna', new Blob(['x']), 'ref.wav', { self: true })
    expect(p.errorKey.value).toBeNull()
    expect(p.error.value).toContain('HTTP 400')
  })
})
