// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * usePreferences.ts - User Preferences Management Composable
 * Issue #753: Additional Customization (Font Size, Accent Colors, Layout Density)
 */

import { ref, watch } from 'vue'
import {
  DEFAULT_LAYOUT_DENSITY, PREFERENCES_STORAGE_KEY, applyLayoutDensity, normaliseLayoutDensity,
  type LayoutDensity,
} from '@autobot/ui'
import { applyLocale, forgetStoredLocale, setLocale, startingLocale } from '@/i18n'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import {
  languageOnAccount, languageOwner, readAccountLanguage, rememberLanguageOnAccount, rememberLanguageOwner,
  writeAccountLanguage,
} from '@/composables/accountLanguage'
import { getApiBase } from '@/config/ssot-config'
import { useUiMode, type UiMode, type UiStart } from '@/composables/useUiMode'
import { useThemeVariant, hasStoredThemeVariant } from '@/composables/useThemeVariant'
import {
  useTheme,
  ACCENT_COLORS,
  type Theme,
  type ThemePreset,
  type AccentColor as ThemeAccentColor,
} from '@/composables/useTheme'

const logger = createLogger('usePreferences')

/** Shape of the prefs persisted per user account (#8988, #9460/#9471). */
interface AccountAppearance {
  reasoning_effort: ReasoningEffort
  theme: Theme
  accent_color: ThemeAccentColor
  layout_density: LayoutDensity
  font_size: FontSize
  theme_preset: ThemePreset
  // #18240: the interface mode and the theme variant follow the user too.
  ui_mode: UiMode
  ui_start: UiStart
  theme_variant: string
}

// Preference types
export type FontSize = 'small' | 'medium' | 'large'
// #18066: one accent type, owned by useTheme. This module's own 5-value copy
// set a second attribute (`data-accent-color`) that a second stylesheet read,
// so the accent applied or not depending on which composable a view called.
// Re-exported rather than redeclared -- a second declaration is the fork.
export type AccentColor = ThemeAccentColor
// #22008: the densities, their storage key and the attribute are the kit's, shared with the SLM.
export type { LayoutDensity }
export type VoiceDisplayMode = 'modal' | 'sidepanel'
export type ContextOverflowMode = 'auto' | 'warn' | 'disabled'
// Reasoning effort default (#9460/#9471) — matches backend UserPreferences pattern.
export type ReasoningEffort = 'auto' | 'low' | 'medium' | 'high'

export interface UserPreferences {
  fontSize: FontSize
  accentColor: AccentColor
  layoutDensity: LayoutDensity
  voiceDisplayMode: VoiceDisplayMode
  language: string
  contextOverflowMode: ContextOverflowMode
  reasoningEffort: ReasoningEffort
}

// Default preferences (#18223: the `theme` accent, so the theme's own primary stands).
// No language: startingLocale() decides it (#24230).
const DEFAULT_PREFERENCES: Omit<UserPreferences, 'language'> = {
  fontSize: 'medium',
  accentColor: 'theme',
  layoutDensity: DEFAULT_LAYOUT_DENSITY,
  voiceDisplayMode: 'sidepanel',
  contextOverflowMode: 'auto',
  reasoningEffort: 'auto'
}

// Reactive preferences state
const fontSize = ref<FontSize>('medium')
const accentColor = ref<AccentColor>('theme')
const layoutDensity = ref<LayoutDensity>(DEFAULT_LAYOUT_DENSITY)
const voiceDisplayMode = ref<VoiceDisplayMode>('sidepanel')
const language = ref<string>('en')
const contextOverflowMode = ref<ContextOverflowMode>('auto')
const reasoningEffort = ref<ReasoningEffort>('auto')

// Debounce window for coalescing appearance changes into one account-sync request (#8988)
const APPEARANCE_SYNC_DEBOUNCE_MS = 600

// Module-level initialization flag (#1502)
let _initialized = false

// #24230: false while the language is only the browser's; it is then never stored.
const languageChosen = ref(false)
// What the saved preferences hold. Only a choice or a reset changes it, so an unknown value stays.
let _preferenceLanguage: string | undefined
// #24362: who is signed in, and how many times the person has chosen or reset the language.
let _account: string | null = null
let _languageChoices = 0

/** True once another tab has signed a different person in: the stored language is then theirs. */
function anotherPersonTookOver(): boolean {
  const owner = languageOwner()
  return !!_account && !!owner && owner !== _account
}

/** Take the starting language: `saved` from the preferences, else what i18n starts in. */
function adoptStartingLanguage(saved?: string): void {
  const { locale, chosen } = startingLocale(saved)
  language.value = locale
  languageChosen.value = chosen
  _preferenceLanguage = saved
}

/** Show the language, storing it only when chosen; English, unstored, if its file will not load. */
async function showLanguage(): Promise<void> {
  try {
    if (languageChosen.value) await setLocale(language.value, () => !anotherPersonTookOver())
    else await applyLocale(language.value)
  } catch (error) {
    logger.warn('Language could not be loaded, showing English', error)
    language.value = 'en'
    languageChosen.value = false
    await applyLocale('en').catch((fallbackError) => logger.error('English could not be loaded', fallbackError))
  }
}

/**
 * Show and store a language on this device; false when a newer request overtook this one.
 * In a tab another person has taken over it is only shown.
 */
async function keepLanguage(code: string): Promise<boolean> {
  let applied: boolean
  try {
    applied = await setLocale(code, () => !anotherPersonTookOver())
  } catch (error) {
    // This request may have overtaken one still loading: ask for the current language again.
    void showLanguage()
    throw error
  }
  if (!applied) return false
  language.value = code
  languageChosen.value = true
  _preferenceLanguage = code
  savePreferences()
  // Asked again here: another tab may have signed someone in while the file loaded.
  if (!anotherPersonTookOver()) rememberLanguageOwner(_account)
  return true
}

/** Drop the language this device holds, so the browser's decides again. */
function dropDeviceLanguage(): void {
  forgetStoredLocale()
  rememberLanguageOnAccount(null)
  rememberLanguageOwner(_account)
  adoptStartingLanguage()
  void showLanguage()
  savePreferences()
}

/**
 * The account holds no language. A device value that it did hold was reset elsewhere and is
 * dropped; one that never reached the account stays.
 */
function dropResetLanguage(): void {
  const wasOnAccount = languageChosen.value && language.value === languageOnAccount()
  if (wasOnAccount && !anotherPersonTookOver()) dropDeviceLanguage()
}

/**
 * Take the language of the person who signed in (#24362). Another person's choice is dropped
 * first, so it stays gone if the read fails. A fresh sign-in applies the account's value. A
 * session restore keeps a device value recorded as this person's; with no such record, or no
 * chosen language, it reads the account and applies what it holds. A choice made meanwhile wins.
 */
async function loadLanguageFromAccount(account: string, opts: { freshSignIn?: boolean } = {}): Promise<void> {
  const owner = languageOwner()
  _account = account
  if (owner && owner !== account) dropDeviceLanguage()
  // Recorded even with nothing chosen, so that another tab can tell who is signed in.
  rememberLanguageOwner(account)
  if (!opts.freshSignIn && owner === account && languageChosen.value) return
  const choices = _languageChoices
  const stored = await readAccountLanguage()
  if (stored === undefined || choices !== _languageChoices || _account !== account) return
  try {
    if (!stored) dropResetLanguage()
    else if ((await keepLanguage(stored)) && !anotherPersonTookOver()) rememberLanguageOnAccount(stored)
  } catch (error) {
    logger.warn('Account language could not be applied', error)
  }
}

/** Signed out: a later choice belongs to nobody's account. */
function leaveAccount(): void {
  _account = null
}

/**
 * Load preferences from localStorage
 */
function loadPreferences(): void {
  let savedLanguage: string | undefined
  try {
    const stored = localStorage.getItem(PREFERENCES_STORAGE_KEY)
    if (stored) {
      const parsed = JSON.parse(stored) as UserPreferences
      fontSize.value = parsed.fontSize || DEFAULT_PREFERENCES.fontSize
      accentColor.value = normaliseAccent(parsed.accentColor || DEFAULT_PREFERENCES.accentColor)
      layoutDensity.value = normaliseLayoutDensity(parsed.layoutDensity)
      voiceDisplayMode.value = parsed.voiceDisplayMode || DEFAULT_PREFERENCES.voiceDisplayMode
      savedLanguage = parsed.language
      contextOverflowMode.value = parsed.contextOverflowMode || DEFAULT_PREFERENCES.contextOverflowMode
      reasoningEffort.value = parsed.reasoningEffort || DEFAULT_PREFERENCES.reasoningEffort

      logger.debug('Preferences loaded from localStorage', {
        fontSize: fontSize.value,
        accentColor: accentColor.value,
        layoutDensity: layoutDensity.value
      })
    } else {
      logger.debug('No stored preferences found, using defaults')
    }
  } catch (error) {
    logger.error('Failed to load preferences from localStorage', error)
  }
  adoptStartingLanguage(savedLanguage)
}

/** The language in the saved preferences as they are now. */
function storedLanguage(): string | undefined {
  return (JSON.parse(localStorage.getItem(PREFERENCES_STORAGE_KEY) ?? '{}') as Partial<UserPreferences>).language
}

/**
 * Save preferences to localStorage
 */
function savePreferences(): void {
  try {
    const preferences: Partial<UserPreferences> = {
      fontSize: fontSize.value,
      accentColor: accentColor.value,
      layoutDensity: layoutDensity.value,
      voiceDisplayMode: voiceDisplayMode.value,
      // Undefined until saved or chosen, so left out of the JSON (#24230).
      language: anotherPersonTookOver() ? storedLanguage() : _preferenceLanguage,
      contextOverflowMode: contextOverflowMode.value,
      reasoningEffort: reasoningEffort.value
    }
    localStorage.setItem(PREFERENCES_STORAGE_KEY, JSON.stringify(preferences))
    logger.debug('Preferences saved to localStorage', preferences)
  } catch (error) {
    logger.error('Failed to save preferences to localStorage', error)
  }
}

/**
 * Apply font size preference to document root
 */
function applyFontSize(size: FontSize): void {
  const root = document.documentElement
  root.setAttribute('data-font-size', size)
  logger.debug(`Font size applied: ${size}`)
}

/** #18066: `emerald` was this module's name for the same colour `accents.css`
 * calls `green` (both `#10b981`). A stored `emerald` maps forward so nobody's
 * saved preference is silently dropped. */
function normaliseAccent(color: string): ThemeAccentColor {
  // `emerald` was this module's name for the colour accents.css calls `green`.
  const mapped = color === 'emerald' ? 'green' : color
  // A stored value is untrusted input: localStorage survives renames and
  // hand-editing. An unrecognised accent used to reach setAccentColor and set
  // a data-accent with no matching rule, so no accent applied at all and
  // nothing said why. Fall back to the default instead of writing a dead one.
  return (ACCENT_COLORS as readonly string[]).includes(mapped)
    ? (mapped as ThemeAccentColor)
    : (DEFAULT_PREFERENCES.accentColor as ThemeAccentColor)
}

/**
 * Apply accent color preference to document root
 */
function applyAccentColor(color: AccentColor): void {
  // #18066: delegate to the canonical owner instead of setting a rival
  // attribute. `data-accent-color` is retired; `accents.css` reads `data-accent`.
  useTheme().setAccentColor(normaliseAccent(color))
  logger.debug(`Accent color applied: ${color}`)
}

/**
 * Main composable function
 */
export function usePreferences() {
  // Theme owns base mode / accent / preset; usePreferences owns density / fontSize.
  // Both are persisted together to the account so choices follow the user (#8988).
  const theme = useTheme()
  const uiMode = useUiMode()
  const variant = useThemeVariant()

  /**
   * Persist all appearance prefs to the user account (source of truth across devices).
   * localStorage stays a write-through cache (already updated by each setter).
   */
  async function saveAppearanceToBackend(): Promise<void> {
    try {
      const payload: AccountAppearance = {
        reasoning_effort: reasoningEffort.value,
        theme: theme.theme.value,
        accent_color: theme.accentColor.value,
        layout_density: layoutDensity.value,
        font_size: fontSize.value,
        theme_preset: theme.preset.value ?? 'auto',
        ui_mode: uiMode.uiMode.value,
        ui_start: uiMode.uiStart.value,
        theme_variant: variant.themeVariant.value,
      }
      // The endpoint is a partial PATCH (#18240): every field sent here is
      // written, every field omitted is left alone. All are sent so a stale
      // device cannot silently keep an older value for one of them.
      await apiClient.patch(`${getApiBase()}/users/me/preferences`, payload)
      logger.debug('Appearance prefs saved to account', payload)
    } catch (error) {
      logger.warn('Could not save appearance prefs to account', error)
    }
  }

  /**
   * The account's `default` variant is also what a user who never chose gets, so
   * it only overrides a device that holds an explicit choice (a deployment may
   * pin another build-time default). Any other id is the user's own pick; an
   * id this deployment no longer installs reverts inside setThemeVariant.
   */
  async function applyAccountVariant(id: string | undefined): Promise<void> {
    if (!id || id === variant.themeVariant.value) return
    if (id === 'default' && !hasStoredThemeVariant()) return
    try {
      await variant.setThemeVariant(id)
    } catch (error) {
      logger.warn('Account theme variant could not be applied', error)
    }
  }

  /**
   * Load appearance prefs from the user account and apply them. Called after login
   * so a fresh device inherits the user's stored theme/accent/density.
   *
   * Every account appearance field (theme, accent, preset, density, font size,
   * reasoning effort, interface mode, theme variant) applies only at a fresh
   * sign-in (owner decision 2026-10-12): on a session restore the device's
   * current values are kept, never overwritten. Changes still save to the account.
   */
  async function loadAppearanceFromBackend(opts: { freshSignIn?: boolean } = {}): Promise<void> {
    if (!opts.freshSignIn) return
    try {
      const res = await apiClient.get<{ data?: { preferences?: AccountAppearance } }>(
        `${getApiBase()}/users/me/preferences`
      )
      const prefs = res.data?.preferences
      if (!prefs) return

      if (prefs.theme_preset && prefs.theme_preset !== 'auto') {
        theme.setPreset(prefs.theme_preset)
      } else {
        if (prefs.theme) theme.setTheme(prefs.theme)
        if (prefs.accent_color) theme.setAccentColor(prefs.accent_color)
      }
      if (prefs.layout_density) setLayoutDensity(normaliseLayoutDensity(prefs.layout_density))
      if (prefs.font_size) setFontSize(prefs.font_size)
      if (prefs.reasoning_effort) setReasoningEffort(prefs.reasoning_effort)
      uiMode.applyAccount(prefs.ui_mode, prefs.ui_start)
      await applyAccountVariant(prefs.theme_variant)
      logger.debug('Appearance prefs loaded from account', prefs)
    } catch (error) {
      logger.warn('Could not load appearance prefs from account', error)
    }
  }

  // Initialize once: load preferences, apply to DOM, register watchers (#1502)
  if (!_initialized) {
    _initialized = true

    loadPreferences()

    // Apply current preferences (#1331, #1547: always set html[lang]; #1337: and html[dir] for RTL)
    applyFontSize(fontSize.value)
    applyAccentColor(accentColor.value)
    applyLayoutDensity(layoutDensity.value)
    void showLanguage()

    // Debounced account sync so rapid changes coalesce into one request (#8988)
    let _appearanceSyncTimer: ReturnType<typeof setTimeout> | null = null
    const _scheduleAppearanceSync = (): void => {
      if (_appearanceSyncTimer) clearTimeout(_appearanceSyncTimer)
      _appearanceSyncTimer = setTimeout(() => {
        void saveAppearanceToBackend()
      }, APPEARANCE_SYNC_DEBOUNCE_MS)
    }

    // Watch for changes and persist (localStorage write-through + account sync)
    watch(fontSize, (newSize) => {
      applyFontSize(newSize)
      savePreferences()
      _scheduleAppearanceSync()
    })

    watch(accentColor, (newColor) => {
      applyAccentColor(newColor)
      savePreferences()
    })

    watch(layoutDensity, (newDensity) => {
      applyLayoutDensity(newDensity)
      savePreferences()
      _scheduleAppearanceSync()
    })

    // Theme owns base mode / accent / preset; useUiMode owns the interface
    // mode and useThemeVariant the variant -- sync all of them to the account too
    watch([theme.theme, theme.accentColor, theme.preset, uiMode.uiMode, uiMode.uiStart, variant.themeVariant], () => {
      _scheduleAppearanceSync()
    })

    watch(voiceDisplayMode, () => {
      savePreferences()
    })

    watch(contextOverflowMode, () => {
      savePreferences()
    })

    // Reasoning effort default follows the user across devices (#9460/#9471)
    watch(reasoningEffort, () => {
      savePreferences()
      _scheduleAppearanceSync()
    })
  }

  /**
   * Set font size preference
   */
  function setFontSize(size: FontSize): void {
    fontSize.value = size
  }

  /**
   * Set accent color preference
   */
  function setAccentColor(color: AccentColor): void {
    accentColor.value = color
  }

  /**
   * Set layout density preference
   */
  function setLayoutDensity(density: LayoutDensity): void {
    layoutDensity.value = density
  }

  function setVoiceDisplayMode(mode: VoiceDisplayMode): void {
    voiceDisplayMode.value = mode
  }

  function setContextOverflowMode(mode: ContextOverflowMode): void {
    contextOverflowMode.value = mode
  }

  function setReasoningEffort(effort: ReasoningEffort): void {
    reasoningEffort.value = effort
  }

  /**
   * Choose a language. Nothing changes until its file has loaded (#24230): resolves false
   * when a newer request or a reset overtook this one, throws when the file will not load.
   */
  async function setLanguage(code: string): Promise<boolean> {
    _languageChoices++
    if (!(await keepLanguage(code))) return false
    if (_account && !anotherPersonTookOver()) void writeAccountLanguage(code, _account)
    return true
  }

  /**
   * Reset all preferences to defaults. The language default is the browser's (#24230):
   * the stored choice is dropped, as for a visitor who never made one.
   */
  function resetPreferences(): void {
    fontSize.value = DEFAULT_PREFERENCES.fontSize
    accentColor.value = DEFAULT_PREFERENCES.accentColor
    layoutDensity.value = DEFAULT_PREFERENCES.layoutDensity
    voiceDisplayMode.value = DEFAULT_PREFERENCES.voiceDisplayMode
    contextOverflowMode.value = DEFAULT_PREFERENCES.contextOverflowMode
    reasoningEffort.value = DEFAULT_PREFERENCES.reasoningEffort
    _languageChoices++
    // Also saves: the watchers fire only for values that changed, and the language must go regardless.
    if (anotherPersonTookOver()) savePreferences()
    else {
      dropDeviceLanguage()
      if (_account) void writeAccountLanguage(null, _account)
    }
    logger.debug('Preferences reset to defaults')
  }

  // #1331 — expose language preference
  return {
    // State
    fontSize,
    accentColor,
    layoutDensity,
    voiceDisplayMode,
    language,
    languageChosen,
    contextOverflowMode,
    reasoningEffort,

    // Actions
    setFontSize,
    setAccentColor,
    setLayoutDensity,
    setVoiceDisplayMode,
    setLanguage,
    setContextOverflowMode,
    setReasoningEffort,
    loadLanguageFromAccount,
    leaveAccount,
    loadAppearanceFromBackend,
    saveAppearanceToBackend,
    resetPreferences
  }
}
