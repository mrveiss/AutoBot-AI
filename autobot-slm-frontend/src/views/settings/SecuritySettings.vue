<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

import { ref, reactive, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { formatFleetDateTime } from '@/composables/useTimezone'
import {
  useMfaApi,
  type MFASetupResponse,
  type MFAStatusResponse,
} from '@/composables/useMfaApi'
import {
  useApiKeyApi,
  type APIKeyResponse,
  type APIKeyCreate,
  type APIKeyCreateResponse,
} from '@/composables/useApiKeyApi'
import { BaseAlert, BaseModal } from '@autobot/ui'

const { t } = useI18n()
const mfaApi = useMfaApi()
const apiKeyApi = useApiKeyApi()

const loading = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)

const mfaStatus = ref<MFAStatusResponse | null>(null)
const showMFASetupModal = ref(false)
const setupData = ref<MFASetupResponse | null>(null)
const mfaSetupCode = ref('')
const showBackupCodes = ref(false)
const backupCodes = ref<string[]>([])
const disablePassword = ref('')
const showDisableModal = ref(false)
const showRegenerateModal = ref(false)
const regeneratePassword = ref('')

const apiKeys = ref<APIKeyResponse[]>([])
const availableScopes = ref<Record<string, string>>({})
const showCreateKeyModal = ref(false)
const createdKey = ref<APIKeyCreateResponse | null>(null)
const showKeyCreatedModal = ref(false)
const newKeyForm = reactive<APIKeyCreate>({
  name: '',
  description: '',
  scopes: [],
  expires_days: undefined,
})

async function loadMFAStatus(): Promise<void> {
  try {
    mfaStatus.value = await mfaApi.getMFAStatus()
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.securitySettings.failedToLoadMfaStatus')
  }
}

async function startMFASetup(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    setupData.value = await mfaApi.setupMFA()
    showMFASetupModal.value = true
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.securitySettings.failedToStartMfaSetup')
  } finally {
    loading.value = false
  }
}

async function verifyMFASetup(): Promise<void> {
  if (!mfaSetupCode.value || mfaSetupCode.value.length < 6) {
    error.value = t('settings.securitySettings.pleaseEnterAValid6DigitCode')
    return
  }

  loading.value = true
  error.value = null
  try {
    const result = await mfaApi.verifySetup(mfaSetupCode.value)
    if (result.success) {
      success.value = t('settings.securitySettings.mFAEnabledSuccessfully')
      backupCodes.value = setupData.value?.backup_codes || []
      showMFASetupModal.value = false
      showBackupCodes.value = true
      mfaSetupCode.value = ''
      setupData.value = null
      await loadMFAStatus()
    } else {
      error.value = result.message || t('settings.securitySettings.verificationFailed')
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.securitySettings.failedToVerifyMfaCode')
  } finally {
    loading.value = false
  }
}

function cancelMFASetup(): void {
  showMFASetupModal.value = false
  mfaSetupCode.value = ''
  setupData.value = null
}

async function disableMFA(): Promise<void> {
  if (!disablePassword.value) {
    error.value = t('settings.securitySettings.passwordIsRequired')
    return
  }

  loading.value = true
  error.value = null
  try {
    await mfaApi.disableMFA(disablePassword.value)
    success.value = t('settings.securitySettings.mFADisabledSuccessfully')
    showDisableModal.value = false
    disablePassword.value = ''
    await loadMFAStatus()
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.securitySettings.failedToDisableMfa')
  } finally {
    loading.value = false
  }
}

async function regenerateBackupCodes(): Promise<void> {
  if (!regeneratePassword.value) {
    error.value = t('settings.securitySettings.passwordIsRequired')
    return
  }

  loading.value = true
  error.value = null
  try {
    const result = await mfaApi.regenerateBackupCodes(regeneratePassword.value)
    backupCodes.value = result.backup_codes
    showRegenerateModal.value = false
    regeneratePassword.value = ''
    showBackupCodes.value = true
    await loadMFAStatus()
  } catch (e) {
    error.value =
      e instanceof Error ? e.message : t('settings.securitySettings.failedToRegenerateBackupCodes')
  } finally {
    loading.value = false
  }
}

async function loadAPIKeys(): Promise<void> {
  try {
    const result = await apiKeyApi.listKeys()
    apiKeys.value = result.keys
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.securitySettings.failedToLoadApiKeys')
  }
}

async function loadScopes(): Promise<void> {
  try {
    availableScopes.value = await apiKeyApi.getScopes()
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.securitySettings.failedToLoadScopes')
  }
}

function openCreateKeyModal(): void {
  newKeyForm.name = ''
  newKeyForm.description = ''
  newKeyForm.scopes = []
  newKeyForm.expires_days = undefined
  showCreateKeyModal.value = true
}

async function createAPIKey(): Promise<void> {
  if (!newKeyForm.name || newKeyForm.scopes.length === 0) {
    error.value = t('settings.securitySettings.nameAndAtLeastOneScopeAre')
    return
  }

  loading.value = true
  error.value = null
  try {
    createdKey.value = await apiKeyApi.createKey(newKeyForm)
    showCreateKeyModal.value = false
    showKeyCreatedModal.value = true
    await loadAPIKeys()
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.securitySettings.failedToCreateApiKey')
  } finally {
    loading.value = false
  }
}

async function revokeAPIKey(keyId: string): Promise<void> {
  const confirmed = confirm(t('settings.securitySettings.confirmRevokeApiKey'))
  if (!confirmed) return

  loading.value = true
  error.value = null
  try {
    await apiKeyApi.revokeKey(keyId)
    success.value = t('settings.securitySettings.aPIKeyRevoked')
    await loadAPIKeys()
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.securitySettings.failedToRevokeApiKey')
  } finally {
    loading.value = false
  }
}

function copyToClipboard(text: string): void {
  navigator.clipboard.writeText(text)
  success.value = t('settings.securitySettings.copiedToClipboard')
  setTimeout(() => (success.value = null), 3000)
}

onMounted(async () => {
  loading.value = true
  try {
    await Promise.all([loadMFAStatus(), loadAPIKeys(), loadScopes()])
  } finally {
    loading.value = false
  }
})
</script>

<template>
  <div class="p-6 space-y-6">
    <BaseAlert v-if="error" variant="error" :message="error" />

    <BaseAlert v-if="success" variant="success" :message="success" />

    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
      <h2 class="text-xl font-semibold text-autobot-text-primary mb-4">
        {{ $t('settings.securitySettings.twoFactorAuthentication') }}
      </h2>

      <div v-if="mfaStatus?.enabled" class="space-y-4">
        <BaseAlert variant="success" :title="$t('settings.securitySettings.mFAIsEnabled')">
          <p>{{ $t('settings.securitySettings.yourAccountIsProtectedWithValue0', { value0: mfaStatus.method }) }}</p>
          <div class="mt-2">
            <p>{{ $t('settings.securitySettings.backupCodesRemainingValue0', { value0: mfaStatus.backup_codes_remaining }) }}</p>
            <p v-if="mfaStatus.last_verified_at">{{ $t('settings.securitySettings.lastVerifiedValue0', { value0: formatFleetDateTime(mfaStatus.last_verified_at) }) }}</p>
          </div>
        </BaseAlert>

        <div class="flex gap-3">
          <button
            @click="showDisableModal = true"
            class="px-4 py-2 bg-autobot-error-solid text-(--text-on-error) rounded-lg hover:bg-(--color-error-solid-hover)"
          >
            {{ $t('settings.securitySettings.disableMFA') }}
          </button>
          <button
            @click="showRegenerateModal = true"
            class="px-4 py-2 bg-autobot-bg-active text-autobot-text-primary rounded-lg hover:bg-autobot-bg-hover"
          >
            {{ $t('settings.securitySettings.regenerateBackupCodes') }}
          </button>
        </div>
      </div>

      <div v-else class="space-y-4">
        <BaseAlert
          variant="warning"
          :title="$t('settings.securitySettings.mFAIsNotEnabled')"
          :message="$t('settings.securitySettings.enableTwoFactorAuthentication')"
        />

        <button
          @click="startMFASetup"
          :disabled="loading"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50"
        >
          {{ $t('settings.securitySettings.enable2FA') }}
        </button>
      </div>
    </div>

    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
      <div class="flex items-center justify-between mb-4">
        <h2 class="text-xl font-semibold text-autobot-text-primary">{{ $t('settings.securitySettings.aPIKeys') }}</h2>
        <button
          @click="openCreateKeyModal"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover"
        >
          {{ $t('settings.securitySettings.createAPIKey') }}
        </button>
      </div>

      <div v-if="apiKeys.length === 0" class="text-center py-8 text-autobot-text-tertiary">
        <svg
          class="w-12 h-12 mx-auto mb-3 text-autobot-text-tertiary"
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path
            stroke-linecap="round"
            stroke-linejoin="round"
            stroke-width="2"
            d="M15 7a2 2 0 012 2m4 0a6 6 0 01-7.743 5.743L11 17H9v2H7v2H4a1 1 0 01-1-1v-2.586a1 1 0 01.293-.707l5.964-5.964A6 6 0 1121 9z"
          />
        </svg>
        <p>{{ $t('settings.securitySettings.noAPIKeysCreated') }}</p>
      </div>

      <div v-else class="overflow-x-auto">
        <table class="min-w-full divide-y divide-autobot-border">
          <thead class="bg-autobot-bg-secondary">
            <tr>
              <th
                class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider"
              >
                {{ $t('settings.securitySettings.name') }}
              </th>
              <th
                class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider"
              >
                {{ $t('settings.securitySettings.keyPrefix') }}
              </th>
              <th
                class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider"
              >
                {{ $t('settings.securitySettings.scopes') }}
              </th>
              <th
                class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider"
              >
                {{ $t('settings.securitySettings.usage') }}
              </th>
              <th
                class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider"
              >
                {{ $t('settings.securitySettings.expires') }}
              </th>
              <th
                class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider"
              >
                {{ $t('settings.securitySettings.actions') }}
              </th>
            </tr>
          </thead>
          <tbody class="bg-autobot-bg-secondary divide-y divide-autobot-border">
            <tr v-for="key in apiKeys" :key="key.id">
              <td class="px-4 py-3 whitespace-nowrap">
                <div>
                  <div class="text-sm font-medium text-autobot-text-primary">
                    {{ key.name }}
                  </div>
                  <div
                    v-if="key.description"
                    class="text-xs text-autobot-text-tertiary"
                  >
                    {{ key.description }}
                  </div>
                </div>
              </td>
              <td class="px-4 py-3 whitespace-nowrap">
                <code
                  class="text-xs bg-autobot-bg-tertiary px-2 py-1 rounded-sm"
                >{{ key.key_prefix }}...</code>
              </td>
              <td class="px-4 py-3">
                <div class="flex flex-wrap gap-1">
                  <span
                    v-for="scope in key.scopes"
                    :key="scope"
                    class="inline-flex items-center px-2 py-0.5 rounded-sm text-xs font-medium bg-autobot-illus-1-tint text-autobot-text-primary"
                  >
                    {{ scope }}
                  </span>
                </div>
              </td>
              <td class="px-4 py-3 whitespace-nowrap text-sm text-autobot-text-tertiary">
                <div>{{ $t('settings.securitySettings.value0Uses', { value0: key.usage_count }) }}</div>
                <div class="text-xs">{{ formatFleetDateTime(key.last_used_at) }}</div>
              </td>
              <td class="px-4 py-3 whitespace-nowrap text-sm text-autobot-text-tertiary">
                {{ formatFleetDateTime(key.expires_at) }}
              </td>
              <td class="px-4 py-3 whitespace-nowrap text-sm">
                <button
                  @click="revokeAPIKey(key.id)"
                  class="text-autobot-error hover:bg-autobot-pill-bad-bg hover:text-autobot-pill-bad-fg"
                >
                  {{ $t('settings.securitySettings.revoke') }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <BaseModal
      v-model="showMFASetupModal"
      :title="$t('settings.securitySettings.enableTwoFactorAuthentication1')"
      size="sm"
      locked
      :close-label="$t('ui.modal.closeDialog')"
    >
      <div class="space-y-4">
        <div class="text-sm text-autobot-text-secondary">
          <p class="mb-2">
            {{ $t('settings.securitySettings.scanTheQRCode') }}
          </p>
          <div class="bg-autobot-bg-secondary p-4 rounded-sm border border-autobot-border">
            <p class="font-mono text-xs break-all mb-2">
              {{ setupData?.secret }}
            </p>
            <button
              @click="copyToClipboard(setupData?.secret || '')"
              class="text-xs text-autobot-primary hover:text-autobot-primary-hover"
            >
              {{ $t('settings.securitySettings.copySecret') }}
            </button>
          </div>
          <p class="mt-3 text-xs">
            {{ $t('settings.securitySettings.manualEntryURIFor') }}
          </p>
          <div class="bg-autobot-bg-secondary p-2 rounded-sm border border-autobot-border mt-1">
            <p class="font-mono text-xs break-all">
              {{ setupData?.otpauth_uri }}
            </p>
          </div>
        </div>

        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">
            {{ $t('settings.securitySettings.enterVerificationCode') }}
          </label>
          <input
            v-model="mfaSetupCode"
            type="text"
            inputmode="numeric"
            maxlength="6"
            class="block w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            placeholder="000000"
          />
        </div>
      </div>
      <template #actions>
        <button
          @click="verifyMFASetup"
          :disabled="loading || mfaSetupCode.length < 6"
          class="flex-1 px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50"
        >
          {{ $t('settings.securitySettings.verifyAndEnable') }}
        </button>
        <button
          @click="cancelMFASetup"
          :disabled="loading"
          class="px-4 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active"
        >
          {{ $t('settings.securitySettings.cancel') }}
        </button>
      </template>
    </BaseModal>

    <BaseModal
      v-model="showBackupCodes"
      :title="$t('settings.securitySettings.backupCodes')"
      size="sm"
      locked
      :close-label="$t('ui.modal.closeDialog')"
    >
      <div class="space-y-4">
        <BaseAlert variant="warning" size="compact" :message="$t('settings.securitySettings.saveTheseBackupCodes')" />

        <div class="bg-autobot-bg-secondary p-4 rounded-sm border border-autobot-border">
          <div class="grid grid-cols-2 gap-2">
            <code
              v-for="(code, idx) in backupCodes"
              :key="idx"
              class="text-sm font-mono"
            >{{ code }}</code>
          </div>
        </div>
      </div>
      <template #actions>
        <button
          @click="copyToClipboard(backupCodes.join('\n'))"
          class="flex-1 px-4 py-2 bg-autobot-bg-active text-autobot-text-primary rounded-lg hover:bg-autobot-bg-hover"
        >
          {{ $t('settings.securitySettings.copyAll') }}
        </button>
        <button
          @click="showBackupCodes = false"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover"
        >
          {{ $t('settings.securitySettings.done') }}
        </button>
      </template>
    </BaseModal>

    <BaseModal
      v-model="showDisableModal"
      :title="$t('settings.securitySettings.disableMFA')"
      size="sm"
      @close="disablePassword = ''"
      :close-label="$t('ui.modal.closeDialog')"
    >
      <div class="space-y-4">
        <p class="text-sm text-autobot-text-secondary">
          {{ $t('settings.securitySettings.enterYourPasswordTo') }}
        </p>

        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">
            {{ $t('settings.securitySettings.password') }}
          </label>
          <input
            v-model="disablePassword"
            type="password"
            class="block w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            :placeholder="$t('settings.securitySettings.enterYourPassword')"
          />
        </div>
      </div>
      <template #actions>
        <button
          @click="disableMFA"
          :disabled="loading || !disablePassword"
          class="flex-1 px-4 py-2 bg-autobot-error-solid text-(--text-on-error) rounded-lg hover:bg-(--color-error-solid-hover) disabled:opacity-50"
        >
          {{ $t('settings.securitySettings.disableMFA') }}
        </button>
        <button
          @click="
            (showDisableModal = false), (disablePassword = '')
          "
          :disabled="loading"
          class="px-4 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active"
        >
          {{ $t('settings.securitySettings.cancel') }}
        </button>
      </template>
    </BaseModal>

    <BaseModal
      v-model="showRegenerateModal"
      :title="$t('settings.securitySettings.regenerateBackupCodes')"
      size="sm"
      @close="regeneratePassword = ''"
      :close-label="$t('ui.modal.closeDialog')"
    >
      <div class="space-y-4">
        <BaseAlert variant="warning" size="compact" :message="$t('settings.securitySettings.thisWillInvalidateYour')" />

        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">
            {{ $t('settings.securitySettings.password') }}
          </label>
          <input
            v-model="regeneratePassword"
            type="password"
            class="block w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            :placeholder="$t('settings.securitySettings.enterYourPassword')"
          />
        </div>
      </div>
      <template #actions>
        <button
          @click="regenerateBackupCodes"
          :disabled="loading || !regeneratePassword"
          class="flex-1 px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50"
        >
          {{ $t('settings.securitySettings.regenerate') }}
        </button>
        <button
          @click="
            (showRegenerateModal = false),
              (regeneratePassword = '')
          "
          :disabled="loading"
          class="px-4 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active"
        >
          {{ $t('settings.securitySettings.cancel') }}
        </button>
      </template>
    </BaseModal>

    <BaseModal
      v-model="showCreateKeyModal"
      :title="$t('settings.securitySettings.createAPIKey')"
      size="sm"
      :close-label="$t('ui.modal.closeDialog')"
    >
      <div class="space-y-4">
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">
            {{ $t('settings.securitySettings.name') }}
          </label>
          <input
            v-model="newKeyForm.name"
            type="text"
            class="block w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            :placeholder="$t('settings.securitySettings.myAPIKey')"
          />
        </div>

        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">
            {{ $t('settings.securitySettings.descriptionOptional') }}
          </label>
          <input
            v-model="newKeyForm.description"
            type="text"
            class="block w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            :placeholder="$t('settings.securitySettings.whatThisKeyIsFor')"
          />
        </div>

        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-2">
            {{ $t('settings.securitySettings.scopes') }}
          </label>
          <div class="space-y-2 max-h-48 overflow-y-auto">
            <label
              v-for="(description, scope) in availableScopes"
              :key="scope"
              class="flex items-start gap-2"
            >
              <input
                v-model="newKeyForm.scopes"
                type="checkbox"
                :value="scope"
                class="mt-1"
              />
              <div>
                <div class="text-sm font-medium">{{ scope }}</div>
                <div class="text-xs text-autobot-text-tertiary">{{ description }}</div>
              </div>
            </label>
          </div>
        </div>

        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">
            {{ $t('settings.securitySettings.expiration') }}
          </label>
          <select
            v-model="newKeyForm.expires_days"
            class="block w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
          >
            <option :value="undefined">{{ $t('settings.securitySettings.never') }}</option>
            <option :value="30">{{ $t('settings.securitySettings.30Days') }}</option>
            <option :value="60">{{ $t('settings.securitySettings.60Days') }}</option>
            <option :value="90">{{ $t('settings.securitySettings.90Days') }}</option>
            <option :value="365">{{ $t('settings.securitySettings.1Year') }}</option>
          </select>
        </div>
      </div>
      <template #actions>
        <button
          @click="createAPIKey"
          :disabled="loading || !newKeyForm.name || newKeyForm.scopes.length === 0"
          class="flex-1 px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50"
        >
          {{ $t('settings.securitySettings.createKey') }}
        </button>
        <button
          @click="showCreateKeyModal = false"
          :disabled="loading"
          class="px-4 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active"
        >
          {{ $t('settings.securitySettings.cancel') }}
        </button>
      </template>
    </BaseModal>

    <BaseModal
      v-model="showKeyCreatedModal"
      :title="$t('settings.securitySettings.aPIKeyCreated')"
      size="sm"
      locked
      :close-label="$t('ui.modal.closeDialog')"
    >
      <div class="space-y-4">
        <BaseAlert variant="warning" size="compact" :message="$t('settings.securitySettings.thisKeyWillNot')" />

        <div class="bg-autobot-bg-secondary p-4 rounded-sm border border-autobot-border">
          <code class="text-sm font-mono break-all">{{ createdKey?.key }}</code>
        </div>
      </div>
      <template #actions>
        <button
          @click="copyToClipboard(createdKey?.key || '')"
          class="flex-1 px-4 py-2 bg-autobot-bg-active text-autobot-text-primary rounded-lg hover:bg-autobot-bg-hover"
        >
          {{ $t('settings.securitySettings.copyKey') }}
        </button>
        <button
          @click="showKeyCreatedModal = false"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover"
        >
          {{ $t('settings.securitySettings.done') }}
        </button>
      </template>
    </BaseModal>
  </div>
</template>
