// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The interface language kept with a person's own preferences (#24362), and whose choice this
 * device holds. Not the personality profile: that one decides the language the assistant answers
 * in, for everybody.
 */
import { SUPPORTED_LOCALES } from '@/i18n'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { getApiBase } from '@/config/ssot-config'

const logger = createLogger('accountLanguage')

const OWNER_STORAGE_KEY = 'autobot-language-owner'

interface AccountLanguageResponse {
  data?: { preferences?: { ui_language?: string | null } }
}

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
    const res = await apiClient.get<AccountLanguageResponse>(`${getApiBase()}/users/me/preferences`)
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
    await apiClient.patch(`${getApiBase()}/users/me/preferences`, { ui_language: code })
  } catch (error) {
    logger.warn('Could not save the language to the account', error)
  }
}
