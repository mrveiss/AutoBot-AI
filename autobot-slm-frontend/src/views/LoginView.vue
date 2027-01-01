<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * LoginView - Authentication page
 *
 * Issue #754: Added ARIA labels, roles, aria-live for errors,
 * accessible password toggle, and MFA form accessibility.
 */

import { computed, ref, onMounted } from 'vue'
import { BaseAlert, BrandMark, BaseSpinner, Icon } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { safeRedirectTarget } from '@/utils/loginRedirect'
import type { ActiveProviderResponse, useSsoApi } from '@/composables/useSsoApi'

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()
const { t } = useI18n()

// Issue #1016: SSO module lazy-loaded only when providers exist
let ssoApi: ReturnType<typeof useSsoApi> | null = null

const username = ref('')
const password = ref('')
const showPassword = ref(false)
const ssoProviders = ref<ActiveProviderResponse[]>([])
const ssoLoading = ref(false)
const ssoError = ref<string | null>(null)
const mfaCode = ref('')

// #20631: why the router or the SSO callback sent the visitor here.
const queryErrorKey = computed(() => {
  if (!route.query.error) return null
  return route.query.error === 'admin_only' ? 'loginView.adminOnly' : 'loginView.ssoLoginFailed'
})

// #18892: return to the page that sent the operator here (same-app paths only).
function goAfterLogin(): void {
  router.push(safeRedirectTarget(route.query.redirect))
}

async function handleLogin(): Promise<void> {
  const success = await authStore.login(username.value, password.value)
  if (success) {
    goAfterLogin()
  }
}

async function handleMFAVerify(): Promise<void> {
  const success = await authStore.completeMFALogin(mfaCode.value)
  if (success) {
    goAfterLogin()
  }
}

function cancelMFA(): void {
  authStore.resetMFA()
  mfaCode.value = ''
}

async function handleSSOLogin(provider: ActiveProviderResponse): Promise<void> {
  if (!ssoApi) return
  ssoLoading.value = true
  ssoError.value = null
  try {
    if (provider.provider_type === 'ldap' || provider.provider_type === 'active_directory') {
      const response = await ssoApi.loginWithLDAP(provider.id, username.value, password.value)
      authStore.adoptToken(response.access_token)
      await authStore.checkAuth()
      goAfterLogin()
    } else {
      const response = await ssoApi.initiateSSOLogin(provider.id)
      window.location.href = response.redirect_url
    }
  } catch {
    ssoError.value = t('loginView.ssoLoginFailed')
  } finally {
    ssoLoading.value = false
  }
}

// Issue #1016: Lazy-load SSO module only when needed
onMounted(async () => {
  try {
    const { useSsoApi } = await import('@/composables/useSsoApi')
    ssoApi = useSsoApi()
    ssoProviders.value = await ssoApi.getActiveProviders()
  } catch {
    // SSO module or providers not available
  }
})
</script>

<template>
  <main
    id="main-content"
    class="min-h-screen bg-autobot-bg-tertiary flex items-center justify-center p-4"
    :aria-label="$t('loginView.loginPageAria')"
  >
    <div class="w-full max-w-md">
      <!-- Logo/Header -->
      <div class="text-center mb-8">
        <BrandMark :size="64" class="mb-4" />
        <h1 class="text-2xl font-bold text-autobot-text-primary">{{ $t('loginView.serviceLifecycleManager') }}</h1>
        <p class="text-autobot-text-tertiary mt-1">{{ $t('loginView.signInToYour') }}</p>
      </div>

      <!-- Login Form -->
      <div class="bg-autobot-bg-secondary rounded-xl shadow-lg p-8">
        <!-- Standard Login Form -->
        <form
          v-if="!authStore.mfaPending"
          @submit.prevent="handleLogin"
          class="space-y-6"
          :aria-label="$t('loginView.signInForm')"
        >
          <!-- Username -->
          <div>
            <label for="username" class="block text-sm font-medium text-autobot-text-secondary mb-1">
              {{ $t('loginView.username') }}
            </label>
            <div class="relative">
              <div class="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none" aria-hidden="true">
                <Icon name="user" class="text-autobot-text-tertiary" />
              </div>
              <input
                id="username"
                v-model="username"
                type="text"
                required
                autocomplete="username"
                aria-required="true"
                class="block w-full pl-10 pr-3 py-2.5 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-autobot-primary transition-colors"
                :placeholder="$t('loginView.placeholderUsername')"
              />
            </div>
          </div>

          <!-- Password -->
          <div>
            <label for="password" class="block text-sm font-medium text-autobot-text-secondary mb-1">
              {{ $t('loginView.password') }}
            </label>
            <div class="relative">
              <div class="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none" aria-hidden="true">
                <Icon name="lock" class="text-autobot-text-tertiary" />
              </div>
              <input
                id="password"
                v-model="password"
                :type="showPassword ? 'text' : 'password'"
                required
                autocomplete="current-password"
                aria-required="true"
                class="block w-full pl-10 pr-10 py-2.5 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-autobot-primary transition-colors"
                :placeholder="$t('loginView.placeholderPassword')"
              />
              <button
                type="button"
                @click="showPassword = !showPassword"
                class="absolute inset-y-0 right-0 pr-3 flex items-center"
                :aria-label="showPassword ? $t('loginView.hidePasswordAria') : $t('loginView.showPasswordAria')"
                :aria-pressed="showPassword"
              >
                <Icon v-if="showPassword" name="eye-slash" class="text-autobot-text-tertiary hover:text-autobot-text-secondary" />
                <Icon v-else name="eye" class="text-autobot-text-tertiary hover:text-autobot-text-secondary" />
              </button>
            </div>
          </div>

          <!-- Error Message -->
          <BaseAlert v-if="authStore.error" variant="error" :message="authStore.error" />
          <BaseAlert v-else-if="queryErrorKey" variant="error" :message="$t(queryErrorKey)" />

          <!-- Submit Button -->
          <button
            type="submit"
            :disabled="authStore.loading"
            class="w-full flex items-center justify-center gap-2 py-2.5 px-4 bg-autobot-primary text-autobot-text-on-primary font-medium rounded-lg hover:bg-autobot-primary-hover focus:ring-4 focus:ring-autobot-primary-light transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >
            <BaseSpinner v-if="authStore.loading" size="sm" />
            <span>{{ authStore.loading ? $t('loginView.signingIn') : $t('loginView.signIn') }}</span>
          </button>
        </form>

        <!-- MFA Verification Form -->
        <div v-else class="space-y-6" role="form" :aria-label="$t('loginView.twoFactorAuthenticationAria')">
          <div class="text-center mb-4">
            <Icon name="lock" size="2xl" class="text-autobot-primary mb-2" />
            <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('loginView.twoFactorAuthentication') }}</h2>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('loginView.enterTheCodeFrom') }}</p>
          </div>

          <div>
            <label for="mfa-code" class="sr-only">{{ $t('loginView.authenticationCode') }}</label>
            <input
              id="mfa-code"
              v-model="mfaCode"
              type="text"
              inputmode="numeric"
              maxlength="8"
              autocomplete="one-time-code"
              :aria-label="$t('loginView.digitAuthenticationCodeAria')"
              class="block w-full text-center text-2xl tracking-widest py-3 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-autobot-primary"
              :placeholder="$t('loginView.placeholderMfaCode')"
              @keyup.enter="handleMFAVerify"
            />
          </div>

          <BaseAlert v-if="authStore.error" variant="error" :message="authStore.error" />

          <button
            @click="handleMFAVerify"
            :disabled="authStore.loading || mfaCode.length < 6"
            class="w-full py-2.5 px-4 bg-autobot-primary text-autobot-text-on-primary font-medium rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50"
          >
            {{ authStore.loading ? $t('loginView.verifying') : $t('loginView.verify') }}
          </button>

          <button
            @click="cancelMFA"
            type="button"
            class="w-full py-2 text-sm text-autobot-text-tertiary hover:text-autobot-text-secondary"
          >
            {{ $t('loginView.backToLogin') }}
          </button>
        </div>

        <!-- SSO Login Options -->
        <div v-if="ssoProviders.length > 0 && !authStore.mfaPending" class="mt-6">
          <div class="relative my-6" aria-hidden="true">
            <div class="absolute inset-0 flex items-center">
              <div class="w-full border-t border-autobot-border-strong"></div>
            </div>
            <div class="relative flex justify-center text-sm">
              <span class="px-3 bg-autobot-bg-secondary text-autobot-text-tertiary">{{ $t('loginView.orContinueWith') }}</span>
            </div>
          </div>

          <div class="space-y-3" role="group" :aria-label="$t('loginView.singleSignOnProvidersAria')">
            <button
              v-for="provider in ssoProviders"
              :key="provider.id"
              @click="handleSSOLogin(provider)"
              :disabled="ssoLoading"
              type="button"
              class="w-full flex items-center justify-center gap-3 px-4 py-2.5 bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover text-autobot-text-secondary transition-colors disabled:opacity-50"
              :aria-label="$t('loginView.signInWithProviderAria', { provider: provider.name })"
            >
              <Icon name="key" />
              <span class="text-sm font-medium">{{ provider.name }}</span>
            </button>
          </div>

          <p v-if="ssoError" class="mt-3 text-sm text-autobot-error text-center" role="alert">{{ ssoError }}</p>
        </div>

        <!-- Footer (Issue #1017: admin recovery guidance) -->
        <div class="mt-6 pt-6 border-t border-autobot-border space-y-2">
          <p class="text-center text-sm text-autobot-text-tertiary">
            {{ $t('loginView.autoBotServiceLifecycleManager') }}
          </p>
          <p class="text-center text-xs text-autobot-text-tertiary">
            {{ $t('loginView.lockedOutRun') }} <code class="bg-autobot-bg-tertiary px-1 py-0.5 rounded-sm text-autobot-text-tertiary">{{ $t('loginView.autobotAdminResetPassword') }}</code> {{ $t('loginView.onTheServerOr') }}
          </p>
        </div>
      </div>

    </div>
  </main>
</template>

<!-- Issue #1012: Explicit focus styles — Tailwind ring vars may not initialize
     correctly on all builds; scoped CSS guarantees WCAG 2.4.7 compliance. -->
<style scoped>
input:focus-visible,
button:focus-visible {
  outline: 2px solid var(--focus);
  outline-offset: 2px;
}
</style>
