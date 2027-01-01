// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** Whether speech may leave AutoBot is the signed-in person's own choice, on a shared computer too (#20094). */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { browserSpeechChosen, setBrowserSpeechChosen } from '@/composables/browserSpeech'
import { useUserStore, type UserProfile } from '../useUserStore'

// A sign-in of someone who had switched it on asks whether it is allowed (#24219).
vi.mock('@/utils/ApiClient', () => ({ default: { call: async () => ({ browser_recogniser_allowed: false }) } }))

const signIn = (username: string) =>
  useUserStore().login({ id: username, username, displayName: username, role: 'user' } as UserProfile, { token: 't' })

describe('useUserStore and the speech engine choice', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
  })

  it('ends with the sign-out, is not passed on, and is there again for the person who made it', () => {
    signIn('ada')
    setBrowserSpeechChosen(true)

    useUserStore().logout()
    expect(browserSpeechChosen.value).toBe(false)
    signIn('grace')
    expect(browserSpeechChosen.value).toBe(false)

    useUserStore().logout()
    signIn('ada')
    expect(browserSpeechChosen.value).toBe(true)
  })
})
