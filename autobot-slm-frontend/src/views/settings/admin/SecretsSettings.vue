// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, BaseButton, createDateFormatter, httpErrorText, isHttpError, ownValue } from '@autobot/ui'
/**
 * SecretsSettings - System Secrets Management (#1417)
 *
 * Admin-only page for managing encrypted system tokens
 * (HF_TOKEN, API keys, service credentials).
 * Values are stored encrypted at rest and never displayed.
 */

import { ref, computed, onMounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import {
  useSecretsApi,
  type SecretResponse,
  type SecretCreate,
} from '@/composables/useSecretsApi'
import { isUnanswered } from '@/utils/requestFailure'

const api = useSecretsApi()
const { t } = useI18n()
const route = useRoute()

const loading = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)
const secrets = ref<SecretResponse[]>([])
const secretsLoaded = ref(false)

// Apply-secrets propagation (#11719): which keys have a dependent-role
// mapping, and the outcome of the last "Apply to services" run.
const dependentRolesMapping = ref<Record<string, string[]>>({})
const applyingKey = ref<string | null>(null)
const deletingKey = ref<string | null>(null)
const applyResult = ref<{ key: string; success: boolean; output: string } | null>(null)

const showAddForm = ref(false)
const saving = ref(false)
const newSecret = ref<SecretCreate>({
  key: '',
  value: '',
  category: 'system',
  description: '',
})

// Known secrets the SLM expects an operator to set (#19120). A missing one is
// listed so the operator can add it; a human supplies the value -- this page
// never generates one.
const EXPECTED_SECRETS = [
  {
    key: 'slm_hmac_api_key_secret',
    category: 'system',
    descriptionKey: 'settings.admin.secretsSettings.expectedHashingPepper',
  },
]

const missingExpected = computed(() =>
  secretsLoaded.value
    ? EXPECTED_SECRETS.filter((e) => !secrets.value.some((s) => s.key === e.key))
    : []
)

function setExpected(entry: (typeof EXPECTED_SECRETS)[number]): void {
  newSecret.value = {
    key: entry.key,
    value: '',
    category: entry.category,
    description: t(entry.descriptionKey),
  }
  showAddForm.value = true
}

const editingKey = ref<string | null>(null)
const editValue = ref('')

const categories = [
  { value: 'system', label: t('settings.admin.secretsSettings.categorySystem') },
  { value: 'api_token', label: t('settings.admin.secretsSettings.categoryApiToken') },
  { value: 'service', label: t('settings.admin.secretsSettings.categoryService') },
  { value: 'sso', label: t('settings.admin.secretsSettings.categorySso') },
  { value: 'llm', label: t('settings.admin.secretsSettings.categoryLlm') },
]

// #22661: the SSO and LLM provider forms write keys under these prefixes.
const KEY_PREFIX_CATEGORIES: [string, string][] = [
  ['sso:provider:', 'sso'],
  ['llm:provider:', 'llm'],
]

function categoryOf(secret: { key: string; category: string }): string {
  return KEY_PREFIX_CATEGORIES.find(([prefix]) => secret.key.startsWith(prefix))?.[1] ?? secret.category
}

// What the page says for each refusal code of the SLM secret routes (#23988, #21900): the server sends the code
// with a fixed text and never a key or role name, so the sentence and the names come from here.
const REFUSAL_TEXT: Record<string, string> = {
  secret_exists: 'settings.admin.secretsSettings.refusedExists',  // pragma: allowlist secret
  secret_set_in_configuration: 'settings.admin.secretsSettings.refusedSetInConfiguration',  // pragma: allowlist secret
  secret_not_found: 'settings.admin.secretsSettings.refusedNotFound',  // pragma: allowlist secret
  secret_not_applicable: 'settings.admin.secretsSettings.refusedNotApplicable',  // pragma: allowlist secret
  no_node_uses_secret: 'settings.admin.secretsSettings.refusedNoNode',  // pragma: allowlist secret
  secret_changed_meanwhile: 'settings.admin.secretsSettings.refusedChanged',  // pragma: allowlist secret
}
// After these, or without an answer, the list on the page may be out of date.
const STALE_LIST_CODES = ['secret_exists', 'secret_not_found', 'secret_changed_meanwhile']

/** Say why a request about *key* failed: the refusal's own sentence, else the server's text, else *fallback*.
 *  Without an answer the page cannot know what happened, and says that. */
async function showFailure(e: unknown, key: string, fallback: string): Promise<void> {
  const code = isHttpError(e) ? e.code : null
  if (isUnanswered(e) || (code && STALE_LIST_CODES.includes(code))) await fetchSecrets()
  const roles = ownValue(dependentRolesMapping.value, key, []).join(', ')
  const refusal = ownValue(REFUSAL_TEXT, code, null)
  if (refusal) error.value = t(refusal, { key, roles })
  else if (isUnanswered(e)) error.value = t('settings.admin.secretsSettings.noAnswer', { key })
  else error.value = httpErrorText(e, fallback)
}

async function fetchSecrets(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    secrets.value = await api.listSecrets()
    secretsLoaded.value = true
  } catch (e: unknown) {
    secretsLoaded.value = false
    const fallback = t('settings.admin.secretsSettings.failedToLoadSecrets')
    error.value = isUnanswered(e) ? fallback : httpErrorText(e, fallback)
  } finally {
    loading.value = false
  }
}

async function fetchDependentRolesMapping(): Promise<void> {
  try {
    const result = await api.getDependentRolesMapping()
    dependentRolesMapping.value = result.mapping
  } catch {
    // Non-fatal: the "Apply to services" affordance just won't show (#11719).
    dependentRolesMapping.value = {}
  }
}

function hasDependentRoles(key: string): boolean {
  return ownValue(dependentRolesMapping.value, key, []).length > 0
}

async function applyToServices(key: string): Promise<void> {
  applyingKey.value = key
  applyResult.value = null
  error.value = null
  try {
    const result = await api.applySecret(key)
    applyResult.value = { key, success: result.success, output: result.output }
    if (result.success) {
      success.value = t('settings.admin.secretsSettings.appliedSuccessfully', { key })
      setTimeout(() => { success.value = null }, 3000)
    }
  } catch (e: unknown) {
    await showFailure(e, key, t('settings.admin.secretsSettings.failedToApply'))
  } finally {
    applyingKey.value = null
  }
}

async function addSecret(): Promise<void> {
  const { key, value } = newSecret.value // the form stays editable while the request runs
  if (!key || !value) return
  saving.value = true
  error.value = null
  try {
    await api.createSecret(newSecret.value)
    success.value = t('settings.admin.secretsSettings.secretCreated', { key })
    newSecret.value = { key: '', value: '', category: 'system', description: '' }
    showAddForm.value = false
    await fetchSecrets()
    setTimeout(() => { success.value = null }, 3000)
  } catch (e: unknown) {
    await showFailure(e, key, t('settings.admin.secretsSettings.failedToCreateSecret'))
  } finally {
    saving.value = false
  }
}

async function updateSecretValue(key: string): Promise<void> {
  if (!editValue.value) return
  saving.value = true
  error.value = null
  try {
    await api.updateSecret(key, { value: editValue.value })
    success.value = t('settings.admin.secretsSettings.secretUpdated', { key })
    editingKey.value = null
    editValue.value = ''
    await fetchSecrets()
    setTimeout(() => { success.value = null }, 3000)
  } catch (e: unknown) {
    await showFailure(e, key, t('settings.admin.secretsSettings.failedToUpdateSecret'))
  } finally {
    saving.value = false
  }
}

async function removeSecret(key: string): Promise<void> {
  if (deletingKey.value || !confirm(t('settings.admin.secretsSettings.confirmDeleteSecret', { key }))) return
  deletingKey.value = key
  error.value = null
  try {
    await api.deleteSecret(key)
    success.value = t('settings.admin.secretsSettings.secretDeleted', { key })
    await fetchSecrets()
    setTimeout(() => { success.value = null }, 3000)
  } catch (e: unknown) {
    await showFailure(e, key, t('settings.admin.secretsSettings.failedToDeleteSecret'))
  } finally {
    deletingKey.value = null
  }
}

function startEdit(key: string): void {
  editingKey.value = key
  editValue.value = ''
}

function cancelEdit(): void {
  editingKey.value = null
  editValue.value = ''
}

const formatDate = createDateFormatter()

function categoryLabel(value: string): string {
  return categories.find((c) => c.value === value)?.label || value
}

// #22630: other SLM pages link here with ?key=<name>. An existing key opens its
// edit row; a missing one opens the add form with the name filled in.
let handledKey: string | null = null // a requested key is acted on once, not again after every refresh

function openRequestedKey(): void {
  const requested = route.query.key
  // The link was cleared: forget it, so the same ?key= arriving again reopens its row.
  if (!requested) handledKey = null
  if (typeof requested !== 'string' || !requested || requested === handledKey) return
  // A request in flight settles the lookup: wait for it (the loading watcher re-runs this) instead of
  // reporting an error for a list that has not been read yet.
  if (loading.value) return
  if (!secretsLoaded.value) {
    // The completed lookup failed: keep its message visible rather than skip silently.
    error.value = error.value || t('settings.admin.secretsSettings.failedToLoadSecrets')
    return
  }
  handledKey = requested
  if (secrets.value.some((s) => s.key === requested)) {
    if (editingKey.value !== requested) startEdit(requested)
    return
  }
  prefillNewSecret(requested)
  showAddForm.value = true
}

// A draft belongs to one key: asking for a different key starts an empty one, so a value typed for key A
// is never sent under key B.
function prefillNewSecret(requested: string): void {
  const draft = newSecret.value
  newSecret.value =
    draft.key === requested
      ? { ...draft, category: categoryOf({ key: requested, category: draft.category }) }
      : { key: requested, value: '', description: '', category: categoryOf({ key: requested, category: draft.category }) }
}

onMounted(() => {
  void fetchSecrets()
  fetchDependentRolesMapping()
})

// The requested ?key= is handled once the list has settled, and again when a later ?key= change
// (same page, new link) arrives.
watch(loading, (isLoading) => {
  if (!isLoading) openRequestedKey()
})
watch(
  () => route.query.key,
  () => openRequestedKey()
)
</script>

<template>
  <div class="p-6 space-y-6">
    <!-- Messages -->
    <BaseAlert v-if="error" variant="error" :message="error" dismissible :dismiss-label="$t('settings.admin.secretsSettings.dismissError')" @dismiss="error = null" />

    <BaseAlert v-if="success" variant="success" :message="success" />

    <!-- Header -->
    <div class="flex items-center justify-between">
      <div>
        <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.admin.secretsSettings.systemSecrets') }}</h2>
        <p class="text-sm text-autobot-text-tertiary mt-1">
          {{ $t('settings.admin.secretsSettings.encryptedTokensAndCredentials') }}
        </p>
      </div>
      <button
        class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors text-sm font-medium"
        @click="showAddForm = !showAddForm"
      >
        {{ showAddForm ? $t('settings.admin.secretsSettings.cancel') : $t('settings.admin.secretsSettings.addSecret') }}
      </button>
    </div>

    <!-- Add Secret Form -->
    <div v-if="showAddForm" class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-5 space-y-4">
      <h3 class="font-medium text-autobot-text-primary">{{ $t('settings.admin.secretsSettings.newSecret') }}</h3>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.secretsSettings.key') }}</label>
          <input
            v-model="newSecret.key"
            type="text"
            :placeholder="$t('settings.admin.secretsSettings.placeholderKey')"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm"
          />
        </div>
        <div>
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.secretsSettings.category') }}</label>
          <select
            v-model="newSecret.category"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm"
          >
            <option v-for="cat in categories" :key="cat.value" :value="cat.value">
              {{ cat.label }}
            </option>
          </select>
        </div>
        <div class="md:col-span-2">
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.secretsSettings.value') }}</label>
          <input
            v-model="newSecret.value"
            type="password"
            :placeholder="$t('settings.admin.secretsSettings.placeholderValue')"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm font-mono"
          />
        </div>
        <div class="md:col-span-2">
          <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.secretsSettings.description') }}</label>
          <input
            v-model="newSecret.description"
            type="text"
            :placeholder="$t('settings.admin.secretsSettings.placeholderDescription')"
            class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm"
          />
        </div>
      </div>
      <div class="flex justify-end">
        <button
          :disabled="!newSecret.key || !newSecret.value || saving"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed transition-colors text-sm font-medium"
          @click="addSecret"
        >
          {{ saving ? $t('settings.admin.secretsSettings.saving') : $t('settings.admin.secretsSettings.createSecret') }}
        </button>
      </div>
    </div>

    <!-- Known secrets that are not set yet (#19120) -->
    <BaseAlert
      v-for="entry in (loading ? [] : missingExpected)"
      :key="entry.key"
      variant="warning"
      :title="entry.key"
    >
      <p>{{ $t(entry.descriptionKey) }}</p>
      <p class="text-xs mt-1">{{ $t('settings.admin.secretsSettings.expectedMissing') }}</p>
      <template #actions>
        <BaseButton variant="primary" size="sm" @click="setExpected(entry)">
          {{ $t('settings.admin.secretsSettings.expectedSetValue') }}
        </BaseButton>
      </template>
    </BaseAlert>

    <!-- Loading -->
    <div v-if="loading" class="flex items-center justify-center py-12">
      <div class="animate-spin rounded-full h-8 w-8 border-b-2 border-autobot-primary"></div>
    </div>

    <!-- Empty State -->
    <div
      v-else-if="secrets.length === 0"
      class="text-center py-12 bg-autobot-bg-secondary rounded-lg border border-autobot-border"
    >
      <svg
        class="mx-auto h-12 w-12 text-autobot-text-tertiary"
        fill="none"
        stroke="currentColor"
        viewBox="0 0 24 24"
      >
        <path
          stroke-linecap="round"
          stroke-linejoin="round"
          stroke-width="2"
          d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z"
        />
      </svg>
      <h3 class="mt-2 text-sm font-medium text-autobot-text-primary">{{ $t('settings.admin.secretsSettings.noSecretsConfigured') }}</h3>
      <p class="mt-1 text-sm text-autobot-text-tertiary">{{ $t('settings.admin.secretsSettings.addSystemTokensLike') }}</p>
    </div>

    <!-- Secrets Table -->
    <div v-else class="bg-autobot-bg-secondary border border-autobot-border rounded-lg overflow-hidden">
      <table class="min-w-full divide-y divide-autobot-border">
        <thead class="bg-autobot-bg-secondary">
          <tr>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">
              {{ $t('settings.admin.secretsSettings.key') }}
            </th>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">
              {{ $t('settings.admin.secretsSettings.category') }}
            </th>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">
              {{ $t('settings.admin.secretsSettings.description') }}
            </th>
            <th class="px-6 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">
              {{ $t('settings.admin.secretsSettings.updated') }}
            </th>
            <th class="px-6 py-3 text-right text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">
              {{ $t('settings.admin.secretsSettings.actions') }}
            </th>
          </tr>
        </thead>
        <tbody class="divide-y divide-autobot-border">
          <template v-for="secret in secrets" :key="secret.id">
            <tr>
              <td class="px-6 py-4 whitespace-nowrap">
                <span class="text-sm font-mono font-medium text-autobot-text-primary">{{ secret.key }}</span>
              </td>
              <td class="px-6 py-4 whitespace-nowrap">
                <span
                  class="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium"
                  :class="{
                    'bg-autobot-illus-1-tint text-autobot-text-primary': secret.category === 'system',
                    'bg-autobot-illus-2-tint text-autobot-text-primary':
                      ['api_token', 'sso'].includes(categoryOf(secret)),
                    'bg-autobot-illus-3-tint text-autobot-text-primary':
                      ['service', 'llm'].includes(categoryOf(secret)),
                  }"
                >
                  {{ categoryLabel(categoryOf(secret)) }}
                </span>
              </td>
              <td class="px-6 py-4 text-sm text-autobot-text-tertiary">
                {{ secret.description || '-' }}
                <p v-if="hasDependentRoles(secret.key)" class="mt-1 text-xs text-autobot-warning">
                  {{ $t('settings.admin.secretsSettings.staleValueHint') }}
                </p>
              </td>
              <td class="px-6 py-4 whitespace-nowrap text-sm text-autobot-text-tertiary">
                {{ formatDate(secret.updated_at) }}
              </td>
              <td class="px-6 py-4 whitespace-nowrap text-right text-sm">
                <template v-if="editingKey === secret.key">
                  <div class="flex items-center gap-2 justify-end">
                    <input
                      v-model="editValue"
                      type="password"
                      :placeholder="$t('settings.admin.secretsSettings.placeholderNewValue')"
                      class="w-48 px-2 py-1 border border-autobot-border-strong rounded-sm text-sm font-mono"
                    />
                    <button
                      :disabled="!editValue || saving"
                      class="text-autobot-success hover:bg-autobot-pill-ok-bg hover:text-autobot-pill-ok-fg disabled:opacity-50"
                      @click="updateSecretValue(secret.key)"
                    >
                      {{ $t('settings.admin.secretsSettings.save') }}
                    </button>
                    <button class="text-autobot-text-tertiary hover:text-autobot-text-secondary" @click="cancelEdit">
                      {{ $t('settings.admin.secretsSettings.cancel') }}
                    </button>
                  </div>
                </template>
                <template v-else>
                  <button
                    v-if="hasDependentRoles(secret.key)"
                    :disabled="applyingKey === secret.key"
                    class="text-autobot-warning hover:bg-autobot-pill-warn-bg hover:text-autobot-pill-warn-fg mr-3 disabled:opacity-50"
                    @click="applyToServices(secret.key)"
                  >
                    {{ applyingKey === secret.key
                      ? $t('settings.admin.secretsSettings.applying')
                      : $t('settings.admin.secretsSettings.applyToServices') }}
                  </button>
                  <button
                    class="text-autobot-text-link hover:bg-autobot-pill-info-bg hover:text-autobot-pill-info-fg mr-3"
                    @click="startEdit(secret.key)"
                  >
                    {{ $t('settings.admin.secretsSettings.update') }}
                  </button>
                  <button
                    class="text-autobot-error hover:bg-autobot-pill-bad-bg hover:text-autobot-pill-bad-fg disabled:opacity-50"
                    :disabled="deletingKey !== null"
                    @click="removeSecret(secret.key)"
                  >
                    {{ $t('settings.admin.secretsSettings.delete') }}
                  </button>
                </template>
              </td>
            </tr>
            <tr v-if="applyResult && applyResult.key === secret.key">
              <td colspan="5" class="px-6 py-3 bg-autobot-bg-secondary">
                <p class="text-xs font-medium mb-1" :class="applyResult.success ? 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg' : 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'">
                  {{ applyResult.success
                    ? $t('settings.admin.secretsSettings.applySuccess')
                    : $t('settings.admin.secretsSettings.applyFailed') }}
                </p>
                <pre class="bg-autobot-bg-tertiary text-autobot-success text-xs p-3 rounded-sm overflow-auto max-h-48">{{ applyResult.output }}</pre>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>

    <BaseAlert
      variant="info"
      :title="$t('settings.admin.secretsSettings.aboutSystemSecrets')"
      :message="$t('settings.admin.secretsSettings.aboutSystemSecretsBody')"
    />
  </div>
</template>
