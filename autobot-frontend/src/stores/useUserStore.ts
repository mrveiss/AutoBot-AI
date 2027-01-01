// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { ref, computed, watch } from 'vue'
import { ROLE_PERMISSIONS } from '@/types/_generated/workflow'
import type { Role } from '@/types/_generated/workflow'
import { defineStore } from 'pinia'
import { createLogger } from '@/utils/debugUtils'
import { browserSpeechFor } from '@/composables/browserSpeech'
import { clearMediaTickets } from '@/utils/clearMediaTickets'
import { getApiBase } from '@/config/ssot-config'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { extractResponseErrorDetail } from '@/utils/errorExtract'
import { silenceLimit } from '@/utils/silenceLimit'
import { isRealAuthToken } from '@/utils/authToken'
import { isAdminRole } from '@/constants/roles'
import type { EffectiveTheme } from '@/composables/useTheme'

const logger = createLogger('useUserStore')

export interface UserProfile {
  id: string
  username: string
  email?: string
  displayName: string
  avatar?: string
  /** The canonical backend vocabulary, generated -- no phantom `viewer` (#14937). */
  role: Role
  preferences: UserPreferences
  createdAt: Date
  lastLoginAt?: Date
}

export interface UserPreferences {
  theme: EffectiveTheme | 'auto'
  language: string
  timezone: string
  notifications: {
    email: boolean
    browser: boolean
    sound: boolean
  }
  ui: {
    sidebarCollapsed: boolean
    compactMode: boolean
    showTooltips: boolean
    animationsEnabled: boolean
  }
  accessibility: {
    highContrast: boolean
    reducedMotion: boolean
    fontSize: 'small' | 'medium' | 'large'
    keyboardNavigation: boolean
  }
  chat: {
    autoSave: boolean
    messageHistory: number
    typingIndicators: boolean
    timestamps: boolean
  }
}

export interface AuthState {
  isAuthenticated: boolean
  token?: string
  refreshToken?: string
  expiresAt?: Date
}

/** How long the server may stay silent (#23996): on a session check, and on a password change, which hashes. */
const SESSION_CHECK_SILENCE_MS = 5000
const PASSWORD_CHANGE_SILENCE_MS = 30_000

export const useUserStore = defineStore('user', () => {
  // State
  const authState = ref<AuthState>({
    isAuthenticated: false
  })

  const currentUser = ref<UserProfile | null>(null)
  // #20094: whether speech may leave AutoBot is each person's own choice, on a shared computer too
  watch(() => currentUser.value?.username ?? null, browserSpeechFor, { immediate: true, flush: 'sync' })

  // Counts fresh sign-ins (login() only). A session restore from storage or the
  // backend never bumps it, so consumers can tell a sign-in from a reload (#18240).
  const signInCount = ref(0)

  const defaultPreferences: UserPreferences = {
    theme: 'light',
    language: 'en',
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    notifications: {
      email: true,
      browser: true,
      sound: false
    },
    ui: {
      sidebarCollapsed: false,
      compactMode: false,
      showTooltips: true,
      animationsEnabled: true
    },
    accessibility: {
      highContrast: false,
      reducedMotion: false,
      fontSize: 'medium',
      keyboardNavigation: false
    },
    chat: {
      autoSave: true,
      messageHistory: 100,
      typingIndicators: true,
      timestamps: true
    }
  }

  // Computed
  const isAuthenticated = computed(() => authState.value.isAuthenticated)

  // #14937: mirrors backend is_admin_role() — admits every administrative
  // role (admin AND superadmin), not just a literal 'admin' comparison.
  const isAdmin = computed(() => isAdminRole(currentUser.value?.role))

  // Holds Permission.SERVICE_MANAGEMENT (service.management). Derived from the
  // generated ROLE_PERMISSIONS map (autobot_shared/auth/permissions.py, #10198),
  // so it cannot drift: superadmin inherits admin's set (#19125).
  // Fail-safe: unknown role → false (hidden).
  const hasServiceManagement = computed(() => {
    const role = currentUser.value?.role as Role | undefined
    const granted = role ? ROLE_PERMISSIONS[role] : undefined
    return !!granted && granted.includes('service.management')
  })

  const preferences = computed(() => currentUser.value?.preferences || defaultPreferences)

  /** Asked anew each time: a computed value would keep the answer it gave before the token ran out (#21941). */
  function isTokenExpired(): boolean {
    return !!authState.value.expiresAt && new Date() >= authState.value.expiresAt
  }

  // Actions
  function login(user: UserProfile, tokens: { token: string; refreshToken?: string; expiresIn?: number }) {
    signInCount.value += 1
    currentUser.value = user
    authState.value = {
      isAuthenticated: true,
      token: tokens.token,
      refreshToken: tokens.refreshToken,
      expiresAt: tokens.expiresIn ? new Date(Date.now() + tokens.expiresIn * 1000) : undefined
    }

    // Update last login
    if (currentUser.value) {
      currentUser.value.lastLoginAt = new Date()
    }
  }

  function logout() {
    clearMediaTickets()
    currentUser.value = null
    authState.value = {
      isAuthenticated: false
    }
  }

  function updateProfile(updates: Partial<UserProfile>) {
    if (currentUser.value) {
      currentUser.value = {
        ...currentUser.value,
        ...updates
      }
    }
  }

  function updatePreferences(updates: Partial<UserPreferences>) {
    if (currentUser.value) {
      currentUser.value.preferences = {
        ...currentUser.value.preferences,
        ...updates
      }
    }
  }

  function updateLanguage(language: string) {
    updatePreferences({ language })
  }

  function updateTimezone(timezone: string) {
    updatePreferences({ timezone })
  }

  function updateNotificationSettings(notifications: Partial<UserPreferences['notifications']>) {
    updatePreferences({
      notifications: {
        ...preferences.value.notifications,
        ...notifications
      }
    })
  }

  function updateUISettings(ui: Partial<UserPreferences['ui']>) {
    updatePreferences({
      ui: {
        ...preferences.value.ui,
        ...ui
      }
    })
  }

  function updateAccessibilitySettings(accessibility: Partial<UserPreferences['accessibility']>) {
    updatePreferences({
      accessibility: {
        ...preferences.value.accessibility,
        ...accessibility
      }
    })
    applyAccessibilitySettings()
  }

  function updateChatSettings(chat: Partial<UserPreferences['chat']>) {
    updatePreferences({
      chat: {
        ...preferences.value.chat,
        ...chat
      }
    })
  }

  function refreshToken(newToken: string, expiresIn?: number) {
    // Issue #821: Basic validation - reject empty/malformed tokens
    if (!newToken || typeof newToken !== 'string' || newToken.trim().length === 0) {
      logger.warn('refreshToken called with invalid token, ignoring')
      return
    }
    authState.value.token = newToken
    authState.value.expiresAt = expiresIn ? new Date(Date.now() + expiresIn * 1000) : undefined
  }

  // Accessibility helpers. The theme itself is NOT applied here: `data-theme`
  // has exactly one writer, composables/useTheme.ts (#18240, guarded by
  // repo_tests/single_attribute_writer_18240_test.py).
  function applyAccessibilitySettings() {
    const root = document.documentElement
    const settings = preferences.value.accessibility

    // High contrast
    if (settings.highContrast) {
      root.classList.add('high-contrast')
    } else {
      root.classList.remove('high-contrast')
    }

    // Reduced motion
    if (settings.reducedMotion) {
      root.classList.add('reduced-motion')
    } else {
      root.classList.remove('reduced-motion')
    }

    // Font size
    root.classList.remove('font-small', 'font-medium', 'font-large')
    root.classList.add(`font-${settings.fontSize}`)

    // Keyboard navigation
    if (settings.keyboardNavigation) {
      root.classList.add('keyboard-navigation')
    } else {
      root.classList.remove('keyboard-navigation')
    }
  }

  // Initialize user session from storage
  function initializeFromStorage() {
    try {
      const storedAuth = localStorage.getItem('autobot_auth')
      const storedUser = localStorage.getItem('autobot_user')

      if (storedAuth && storedUser) {
        const auth = JSON.parse(storedAuth)
        const user = JSON.parse(storedUser)

        // Only restore when a real JWT token is present. Any legacy
        // `single_user_mode` marker from a retired deployment is rejected (#972, #10861).
        const hasRealToken = isRealAuthToken(auth.token)
        // Check if token is not expired
        if (hasRealToken && (!auth.expiresAt || new Date(auth.expiresAt) > new Date())) {
          authState.value = {
            ...auth,
            expiresAt: auth.expiresAt ? new Date(auth.expiresAt) : undefined
          }
          currentUser.value = {
            ...user,
            createdAt: new Date(user.createdAt),
            lastLoginAt: user.lastLoginAt ? new Date(user.lastLoginAt) : undefined
          }

          applyAccessibilitySettings()
        } else if (hasRealToken && auth.expiresAt && new Date(auth.expiresAt) <= new Date()) {
          // Clear stale expired token so ApiClient doesn't keep sending it (#979)
          logger.warn('Expired token found in storage, clearing');
          localStorage.removeItem('autobot_auth');
          localStorage.removeItem('autobot_user');
        }
      }
    } catch (error) {
      logger.error('Failed to initialize user from storage:', error)
    }
  }

  // Persist user session to storage
  function persistToStorage() {
    try {
      if (authState.value.isAuthenticated && currentUser.value) {
        localStorage.setItem('autobot_auth', JSON.stringify(authState.value))
        localStorage.setItem('autobot_user', JSON.stringify(currentUser.value))
      } else {
        localStorage.removeItem('autobot_auth')
        localStorage.removeItem('autobot_user')
      }
    } catch (error) {
      logger.error('Failed to persist user to storage:', error)
    }
  }

  // Verify a bearer-authenticated session against the backend and restore the
  // user profile. Auth is always enabled (#10713), so this only succeeds when a
  // valid JWT is already attached by fetchWithAuth; there is no auto-auth mode.
  async function checkAuthFromBackend(): Promise<boolean> {
    const silence = silenceLimit(SESSION_CHECK_SILENCE_MS) // 5s timeout, for the headers and for a body that stalls (#23996)
    try {
      // Issue #916: Use relative URL — nginx at .21 proxies /api/* to backend
      const response = await fetchWithAuth(`${getApiBase()}/auth/me`, {
        signal: silence.signal,
        headers: {
          'Accept': 'application/json',
        },
      })

      if (response.ok) {
        const data = await silence.follow(response).json()
        if (data.authenticated) {
          // Restore the profile for the JWT-authenticated session.
          const user: UserProfile = {
            id: data.username,
            username: data.username,
            email: data.email || '',
            displayName: data.username.charAt(0).toUpperCase() + data.username.slice(1),
            role: data.role as UserProfile['role'],
            preferences: defaultPreferences,
            createdAt: new Date(),
            lastLoginAt: new Date()
          }
          currentUser.value = user
          // Preserve the existing JWT (from the login flow / storage). The token
          // is never invented here — overwriting it would drop a valid JWT (#979).
          authState.value = {
            ...authState.value,
            isAuthenticated: true
          }
          logger.info('Restored authenticated session from backend')
          return true
        }
      }
      return false
    } catch (error) {
      // Silently fail on timeout/network errors (don't block login page)
      if (error instanceof Error && error.name === 'AbortError') {
        logger.debug('Backend auth check timed out (5s)')
      } else {
        logger.debug('Backend auth check failed:', error)
      }
      return false
    } finally {
      silence.stop()
    }
  }

  // Change user password
  /** Drop the session here and in storage, so the login page opens (#23803). */
  function endSession(): void {
    logout()
    persistToStorage()
  }

  /** False when the server cannot say, a timeout included: the session is then kept. */
  async function isSessionRejected(): Promise<boolean> {
    const silence = silenceLimit(SESSION_CHECK_SILENCE_MS)
    try {
      return (await fetchWithAuth(`${getApiBase()}/auth/me`, { signal: silence.signal })).status === 401
    } catch {
      return false
    } finally {
      silence.stop()
    }
  }

  /**
   * A changed password ends every session of the account, this one included, so success signs out here.
   * `message` is what the server said, or '' when it said nothing; `signedOut` marks a failure answer
   * after which the session is gone all the same.
   */
  async function changePassword(
    currentPassword: string,
    newPassword: string
  ): Promise<{ success: boolean; message: string; signedOut?: boolean; network?: boolean }> {
    const silence = silenceLimit(PASSWORD_CHANGE_SILENCE_MS)
    try {
      const response = await fetchWithAuth(`${getApiBase()}/auth/change-password`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword
        }),
        signal: silence.signal
      })

      if (!response.ok) {
        const message = await extractResponseErrorDetail(silence.follow(response))
        // A 503 can follow a change that was already saved (#23797), and a 401 is a wrong current password or a
        // session ended elsewhere: ask whether this session still stands.
        const signedOut = [401, 503].includes(response.status) && (await isSessionRejected())
        if (signedOut) endSession()
        return { success: false, message, signedOut }
      }

      logger.info('Password changed successfully')
      endSession()
      return { success: true, message: '' }
    } catch (error) {
      logger.error('Failed to change password:', error)
      return { success: false, message: '', network: true }
    } finally {
      silence.stop()
    }
  }

  return {
    // State
    authState,
    currentUser,
    signInCount,

    // Computed
    isAuthenticated,
    isAdmin,
    hasServiceManagement,
    preferences,
    isTokenExpired,

    // Actions
    login,
    logout,
    updateProfile,
    updatePreferences,
    updateLanguage,
    updateTimezone,
    updateNotificationSettings,
    updateUISettings,
    updateAccessibilitySettings,
    updateChatSettings,
    refreshToken,
    applyAccessibilitySettings,
    initializeFromStorage,
    persistToStorage,
    checkAuthFromBackend,
    changePassword
  }
})
