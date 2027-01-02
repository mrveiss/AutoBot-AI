// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The interface language kept with a person's own preferences (#24362), and whose choice this
 * device holds. Not the personality profile: that one is shared by the whole installation and sets
 * the language typed chat is answered in. A voice conversation asks for the interface language
 * instead, except in realtime mode.
 */
import { SUPPORTED_LOCALES } from '@/i18n'
import type { components } from '@/types/generated/api'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('accountLanguage')

const OWNER_STORAGE_KEY = 'autobot-language-owner'
const ON_ACCOUNT_STORAGE_KEY = 'autobot-language-on-account'

// One write at a time, in the order asked, so that the account ends with the last one.
let writes: Promise<void> = Promise.resolve()

/** Who chose the language this device holds; null when nobody signed in did. */
export function languageOwner(): string | null {
  return localStorage.getItem(OWNER_STORAGE_KEY)
}

export function rememberLanguageOwner(account: string | null): void {
  if (account) localStorage.setItem(OWNER_STORAGE_KEY, account)
  else localStorage.removeItem(OWNER_STORAGE_KEY)
}

/** The language the account was last seen to hold, as taken or saved by this device. */
export function languageOnAccount(): string | null {
  return localStorage.getItem(ON_ACCOUNT_STORAGE_KEY)
}

export function rememberLanguageOnAccount(code: string | null): void {
  if (code) localStorage.setItem(ON_ACCOUNT_STORAGE_KEY, code)
  else localStorage.removeItem(ON_ACCOUNT_STORAGE_KEY)
}

/**
 * The signed-in person's language: null when they never chose one, or the app has no texts for
 * the stored value; undefined when the account could not be read, which says nothing either way.
 */
export async function readAccountLanguage(): Promise<string | null | undefined> {
  try {
    const res = await apiClient.call('get', '/api/users/me/preferences')
    const preferences = res.data?.preferences
    if (!preferences) return undefined
    const code = preferences.ui_language
    return code && SUPPORTED_LOCALES.includes(code) ? code : null
  } catch (error) {
    logger.warn('Could not read the language from the account', error)
    return undefined
  }
}

/** Save the signed-in person's choice after any earlier save; null forgets it. */
export function writeAccountLanguage(code: string | null, account: string): Promise<void> {
  writes = writes.then(() => sendAccountLanguage(code, account))
  return writes
}

/** A failure keeps the device's choice, and never rejects, so that later saves still go. */
async function sendAccountLanguage(code: string | null, account: string): Promise<void> {
  const owner = languageOwner()
  // Another person signed in while this waited its turn: the request would now be theirs.
  if (owner && owner !== account) return
  try {
    // Cast: the route is a partial PATCH, but the generated body type requires every defaulted field.
    const body = { ui_language: code } as components['schemas']['UserPreferences']
    await apiClient.call('patch', '/api/users/me/preferences', { body })
    if (languageOwner() === account) rememberLanguageOnAccount(code)
  } catch (error) {
    logger.warn('Could not save the language to the account', error)
  }
}
