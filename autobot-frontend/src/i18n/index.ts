// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { createI18n } from 'vue-i18n'
import { importLocaleFile } from './localeFiles'

// Issue #12342: the English message bundle (~366KB) is no longer statically
// imported — that pulled the whole locale JSON into the initial chunk on every
// page (incl. /chat). The type is derived without emitting a runtime import;
// messages are loaded lazily via loadLocaleMessages() / initI18n() below.
export type MessageSchema = typeof import('./locales/en.json')

// Derive supported locales from locale files on disk — no manual sync needed (#1675)
const localeModules = import.meta.glob('./locales/*.json')
export const SUPPORTED_LOCALES = Object.keys(localeModules)
  .map(path => path.replace('./locales/', '').replace('.json', ''))
  .sort()

/**
 * Detect the user's preferred locale from browser settings.
 * Matches navigator.languages against SUPPORTED_LOCALES.
 * Returns the first match or 'en' as fallback. (#1336, #1508)
 */
export function detectBrowserLocale(): string {
  const browserLocales = navigator.languages ?? [navigator.language]
  for (const browserLocale of browserLocales) {
    const exact = browserLocale.toLowerCase()
    if (SUPPORTED_LOCALES.includes(exact)) {
      return exact
    }
    const base = exact.split('-')[0]
    if (SUPPORTED_LOCALES.includes(base)) {
      return base
    }
  }
  return 'en'
}

// Written by setLocale() only, so it is absent until a language has been chosen.
const LOCALE_STORAGE_KEY = 'autobot-language'

/**
 * The one decision on which language to start in (#24230): `preferred` (from the saved
 * preferences), else the stored language, else the browser's. A value the app has no texts
 * for is passed over. `chosen` is false for the browser's, so a caller knows not to store it;
 * showing a chosen one stores it under the key, replacing whatever was there.
 */
export function startingLocale(preferred?: string): { locale: string; chosen: boolean } {
  const stored = [preferred, localStorage.getItem(LOCALE_STORAGE_KEY)].find(
    (code): code is string => !!code && SUPPORTED_LOCALES.includes(code),
  )
  return stored ? { locale: stored, chosen: true } : { locale: detectBrowserLocale(), chosen: false }
}

/** Drop the stored choice, so the browser's language decides again (#24230). */
export function forgetStoredLocale(): void {
  localStorage.removeItem(LOCALE_STORAGE_KEY)
}

const i18n = createI18n<[MessageSchema], string>({
  legacy: false,
  locale: startingLocale().locale,
  fallbackLocale: 'en',
  // A non-English locale omits every string it does not translate (#22746), so falling back to
  // English is the designed path, not a fault: warning on it would log once per such key. A key
  // absent from en.json too is caught at build time by scripts/check-i18n-keys.mjs.
  missingWarn: false,
  fallbackWarn: false,
  // Start with no messages — the active locale and the 'en' fallback are
  // loaded (and awaited) by initI18n() before the app mounts (#12342).
  messages: {},
})

/**
 * The active locale code. createI18n<..., string> types `locale` as a plain string, but with
 * legacy:false it is a ref at runtime, so every read/write goes through these two accessors.
 */
export function activeLocale(): string {
  return (i18n.global.locale as unknown as { value: string }).value
}

export function setActiveLocale(locale: string): void {
  ;(i18n.global.locale as unknown as { value: string }).value = locale
}

/**
 * Dynamically load a locale's messages at runtime.
 * Returns true if the locale was loaded successfully.
 */
export async function loadLocaleMessages(locale: string): Promise<boolean> {
  if (i18n.global.availableLocales.includes(locale)) {
    return true
  }

  try {
    const messages = await importLocaleFile(locale)
    i18n.global.setLocaleMessage(locale, messages.default)
    return true
  } catch {
    return false
  }
}

/**
 * Read the text direction from a locale's _meta.dir field.
 * Returns 'rtl' or 'ltr'. Falls back to 'ltr' if _meta.dir is absent. (#1812)
 */
export function getLocaleDir(locale: string): 'rtl' | 'ltr' {
  const messages = i18n.global.getLocaleMessage(locale)
  const meta = (messages as Record<string, unknown>)._meta as Record<string, string> | undefined
  return meta?.dir === 'rtl' ? 'rtl' : 'ltr'
}

// Numbers the locale requests: only the newest may apply and store (#24230).
let latestRequest = 0

/**
 * Show a locale without storing it: loads the locale file if needed, then sets the
 * active locale, html[lang] and html[dir] for RTL languages (#1337, #1812).
 * Resolves false, changing nothing, when a newer request was made while the file
 * loaded. Throws, changing nothing, when the newest request's file cannot be loaded.
 */
export async function applyLocale(locale: string): Promise<boolean> {
  const request = ++latestRequest
  const loaded = await loadLocaleMessages(locale)
  if (request !== latestRequest) return false
  if (!loaded) throw new Error(`Locale file could not be loaded: ${locale}`)
  setActiveLocale(locale)
  document.documentElement.setAttribute('lang', locale)
  document.documentElement.setAttribute('dir', getLocaleDir(locale))
  return true
}

/**
 * Show a chosen locale and store it as the choice; resolves and throws as applyLocale() does.
 * `mayStore` is asked after the load, right before the write.
 */
export async function setLocale(locale: string, mayStore: () => boolean = () => true): Promise<boolean> {
  const applied = await applyLocale(locale)
  if (applied && mayStore()) localStorage.setItem(LOCALE_STORAGE_KEY, locale)
  return applied
}

/**
 * Load the active locale and the English fallback, then set html lang/dir.
 * Awaited by main.ts before app.mount() so the first render never flashes
 * missing strings even when the active locale isn't English (#12342). A locale
 * whose file cannot be loaded gives way to English, which is not stored (#24230).
 */
export async function initI18n(): Promise<void> {
  const wanted = activeLocale()
  const [, loaded] = await Promise.all([
    loadLocaleMessages('en'),
    wanted === 'en' ? Promise.resolve(true) : loadLocaleMessages(wanted),
  ])
  const active = loaded ? wanted : 'en'
  setActiveLocale(active)
  document.documentElement.setAttribute('lang', active)
  document.documentElement.setAttribute('dir', getLocaleDir(active))
}

export default i18n
