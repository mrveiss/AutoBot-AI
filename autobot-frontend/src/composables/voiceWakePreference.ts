// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Each person's choice that hands-free mode answers only after the wake word (#20976). Off by default, and kept per
// signed-in user as the other voice choices are (`browserSpeech.ts`).

import { ref } from 'vue'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('voiceWakePreference')

const STORAGE_PREFIX = 'autobot-voice-wake-word'

let storageKey: string | null = null // the signed-in user's; nobody's choice is kept without a user

export const wakeWordOnly = ref<boolean>(false)

function readStored(): boolean {
  if (storageKey === null) return false
  try {
    return localStorage.getItem(storageKey) === 'on'
  } catch {
    return false
  }
}

/** Take the choice of *username*, or none after a sign-out. */
export function wakeWordFor(username: string | null): void {
  storageKey = username === null ? null : `${STORAGE_PREFIX}:${username}`
  wakeWordOnly.value = readStored()
}

// Another tab flipping the switch applies here too. A null key is that tab's localStorage.clear().
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('storage', (event) => {
    if (event.key === storageKey || event.key === null) wakeWordOnly.value = readStored()
  })
}

/** Persist the choice. One that cannot be stored holds until the page reloads. */
export function setWakeWordOnly(on: boolean): void {
  wakeWordOnly.value = on
  if (storageKey === null) return
  try {
    localStorage.setItem(storageKey, on ? 'on' : 'off')
  } catch (error) {
    logger.warn('Could not store the wake word choice', error)
  }
}
