<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- EndpointEnforcement: per-endpoint overrides of the global access control mode (#580, #17813). -->
<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge, BaseButton, BaseCard, BaseInput, BaseModal, BaseSegmented, EmptyState, ownValue } from '@autobot/ui'
import {
  ENFORCEMENT_MODES,
  ENFORCEMENT_VARIANT,
  type EnforcementMode,
} from '@/composables/useFeatureFlagsApi'

const NS = 'settings.featureFlags.enforcement'
const { t } = useI18n()

const props = defineProps<{
  overrides: Record<string, EnforcementMode>
  globalMode: EnforcementMode
  loading: boolean
}>()

const emit = defineEmits<{
  (e: 'add', endpoint: string, mode: EnforcementMode): void
  (e: 'update', endpoint: string, mode: EnforcementMode): void
  (e: 'remove', endpoint: string): void
}>()

const formOpen = ref(false)
const editing = ref(false)
const removing = ref('')
const form = reactive({ endpoint: '', mode: 'log_only' as EnforcementMode })

const NAMES: Record<EnforcementMode, string> = { disabled: 'Disabled', log_only: 'LogOnly', enforced: 'Enforced' }
const modeLabel = (mode: EnforcementMode): string => {
  const name = ownValue(NAMES, mode, '')
  return name ? t(`${NS}.mode${name}`) : mode
}
const options = computed(() => ENFORCEMENT_MODES.map((value) => ({ value, label: modeLabel(value) })))
const modeHint = computed(() => t(`${NS}.mode${NAMES[form.mode]}Desc`))
const isValid = computed(() => form.endpoint.trim() !== '')
const hasOverrides = computed(() => Object.keys(props.overrides).length > 0)

function openForm(endpoint = '', mode: EnforcementMode = 'log_only'): void {
  editing.value = endpoint !== ''
  form.endpoint = endpoint
  form.mode = mode
  formOpen.value = true
}

function save(): void {
  if (!isValid.value) return
  if (editing.value) emit('update', form.endpoint, form.mode)
  else emit('add', form.endpoint, form.mode)
  formOpen.value = false
}

function remove(): void {
  emit('remove', removing.value)
  removing.value = ''
}
</script>

<template>
  <BaseCard :title="$t('settings.featureFlags.enforcement.title')" :subtitle="$t('settings.featureFlags.enforcement.description')">
    <template #actions>
      <BaseButton size="sm" data-testid="override-add" @click="openForm()">
        {{ $t('settings.featureFlags.enforcement.addOverride') }}
      </BaseButton>
    </template>

    <EmptyState
      v-if="!hasOverrides"
      :title="$t('settings.featureFlags.enforcement.noOverrides')"
      :description="$t('settings.featureFlags.enforcement.noOverridesDesc')"
    />
    <div v-else class="space-y-2">
      <p class="text-sm text-autobot-text-secondary">
        {{ $t('settings.featureFlags.enforcement.globalMode') }} <strong>{{ modeLabel(globalMode) }}</strong>
      </p>
      <div
        v-for="(mode, endpoint) in overrides"
        :key="endpoint"
        class="flex items-center justify-between gap-4 p-3 rounded-lg border border-autobot-border"
      >
        <div class="flex items-center gap-2 flex-wrap">
          <code class="text-sm text-autobot-text-primary">{{ endpoint }}</code>
          <BaseBadge :variant="ownValue(ENFORCEMENT_VARIANT, mode, 'neutral')" size="sm" :label="modeLabel(mode)" />
          <span v-if="mode !== globalMode" class="text-xs text-autobot-text-tertiary">
            ({{ $t('settings.featureFlags.enforcement.override') }})
          </span>
        </div>
        <div class="flex gap-2">
          <BaseButton size="sm" variant="secondary" data-testid="override-edit" @click="openForm(String(endpoint), mode)">
            {{ $t('settings.featureFlags.enforcement.edit') }}
          </BaseButton>
          <BaseButton size="sm" variant="error" data-testid="override-remove" @click="removing = String(endpoint)">
            {{ $t('settings.featureFlags.enforcement.removeLabel') }}
          </BaseButton>
        </div>
      </div>
    </div>

    <BaseModal
      v-model="formOpen"
      :close-label="$t('ui.modal.closeDialog')"
      :title="$t(editing ? 'settings.featureFlags.enforcement.editOverride' : 'settings.featureFlags.enforcement.addEndpointOverride')"
    >
      <form class="space-y-4" data-testid="override-form" @submit.prevent="save">
        <BaseInput
          v-model="form.endpoint"
          name="endpoint"
          required
          :disabled="editing"
          :label="$t('settings.featureFlags.enforcement.endpointPath')"
          :placeholder="$t('settings.featureFlags.enforcement.endpointPlaceholder')"
          :helper-text="$t('settings.featureFlags.enforcement.endpointHint')"
        />
        <BaseSegmented v-model="form.mode" :options="options" :aria-label="$t('settings.featureFlags.enforcement.mode')" />
        <p class="text-sm text-autobot-text-tertiary">{{ modeHint }}</p>
      </form>
      <template #actions>
        <BaseButton variant="secondary" type="button" @click="formOpen = false">
          {{ $t('settings.featureFlags.enforcement.cancel') }}
        </BaseButton>
        <BaseButton :disabled="!isValid || loading" data-testid="override-save" @click="save">
          {{ $t('settings.featureFlags.enforcement.save') }}
        </BaseButton>
      </template>
    </BaseModal>

    <BaseModal
      :model-value="removing !== ''"
      :close-label="$t('ui.modal.closeDialog')"
      :title="$t('settings.featureFlags.enforcement.removeOverride')"
      size="sm"
      @close="removing = ''"
    >
      <h4 class="font-semibold text-autobot-text-primary">{{ $t('settings.featureFlags.enforcement.revertTitle') }}</h4>
      <p class="text-sm text-autobot-text-secondary mt-2">
        {{ $t('settings.featureFlags.enforcement.revertDescription', { endpoint: removing }) }}
      </p>
      <template #actions>
        <BaseButton variant="secondary" @click="removing = ''">{{ $t('settings.featureFlags.enforcement.cancel') }}</BaseButton>
        <BaseButton :disabled="loading" data-testid="override-remove-confirm" @click="remove">
          {{ $t('settings.featureFlags.enforcement.remove') }}
        </BaseButton>
      </template>
    </BaseModal>
  </BaseCard>
</template>
