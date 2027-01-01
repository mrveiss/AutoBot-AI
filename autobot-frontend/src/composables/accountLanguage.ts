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

/** Who chose the language this device holds; null when nobody signed in did. */
export function languageOwner(): string | null {
  return localStorage.getItem(OWNER_STORAGE_KEY)
}

export function rememberLanguageOwner(account: string | null): void {
  if (account) localStorage.setItem(OWNER_STORAGE_KEY, account)
  else localStorage.removeItem(OWNER_STORAGE_KEY)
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

/** Save the signed-in person's choice; null forgets it. A failure keeps the device's choice. */
export async function writeAccountLanguage(code: string | null): Promise<void> {
  try {
    // Cast: the route is a partial PATCH, but the generated body type requires every defaulted field.
    const body = { ui_language: code } as components['schemas']['UserPreferences']
    await apiClient.call('patch', '/api/users/me/preferences', { body })
  } catch (error) {
    logger.warn('Could not save the language to the account', error)
  }
}
