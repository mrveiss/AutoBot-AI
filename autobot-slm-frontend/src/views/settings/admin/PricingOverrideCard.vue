<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  PricingOverrideCard: store or remove a manual price for one model (#16825, moved in #17815). The backend wants
  input and output prices above zero and takes a cache price only when there is one (api/schemas_pricing.py).
-->
<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseCard, BaseInput, createLogger } from '@autobot/ui'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import { useAdminPricingApi, type PricingOverrideInput } from '@/composables/useAdminPricingApi'

const NS = 'settings.pricing'
const logger = createLogger('PricingOverrideCard')
const { t } = useI18n()
const { setOverride, deleteOverride } = useAdminPricingApi()

const emptyForm = () => ({ provider: '', model: '', input: '', output: '', cacheRead: '', cacheWrite: '' })
const form = ref(emptyForm())
const showForm = ref(false)
const saving = ref(false)
const saveError = ref('')

const remove = ref({ provider: '', model: '' })
const removing = ref(false)
const removeError = ref('')

function toggleForm(): void {
  showForm.value = !showForm.value
  saveError.value = ''
}

function prices(): PricingOverrideInput {
  const { input, output, cacheRead, cacheWrite } = form.value
  const body: PricingOverrideInput = { input_per_1m: Number(input), output_per_1m: Number(output) }
  if (cacheRead !== '') body.cache_read_per_1m = Number(cacheRead)
  if (cacheWrite !== '') body.cache_write_per_1m = Number(cacheWrite)
  return body
}

async function submitOverride(): Promise<void> {
  const provider = form.value.provider.trim()
  const model = form.value.model.trim()
  if (!provider || !model) {
    saveError.value = t(`${NS}.overrideRequired`)
    return
  }
  saving.value = true
  saveError.value = ''
  try {
    if (!(await setOverride(provider, model, prices()))) {
      saveError.value = t(`${NS}.overrideFailed`)
      return
    }
    showForm.value = false
    form.value = emptyForm()
  } catch (err) {
    saveError.value = autobotApiErrorMessage(err, t(`${NS}.overrideFailed`))
    logger.error('Failed to save the price override', err)
  } finally {
    saving.value = false
  }
}

async function submitRemove(): Promise<void> {
  const provider = remove.value.provider.trim()
  const model = remove.value.model.trim()
  if (!provider || !model) {
    removeError.value = t(`${NS}.overrideRequired`)
    return
  }
  removing.value = true
  removeError.value = ''
  try {
    if (await deleteOverride(provider, model)) remove.value = { provider: '', model: '' }
    else removeError.value = t(`${NS}.overrideNotFound`)
  } catch (err) {
    removeError.value = autobotApiErrorMessage(err, t(`${NS}.removeFailed`))
    logger.error('Failed to remove the price override', err)
  } finally {
    removing.value = false
  }
}
</script>

<template>
  <BaseCard :title="$t('settings.pricing.overrideTitle')" :subtitle="$t('settings.pricing.overrideSubtitle')">
    <template #actions>
      <BaseButton size="sm" variant="secondary" data-testid="pricing-override-toggle" @click="toggleForm">
        {{ showForm ? $t('common.cancel') : $t('settings.pricing.overrideAdd') }}
      </BaseButton>
    </template>

    <form v-if="showForm" class="flex flex-col gap-3 mb-6" data-testid="pricing-override-form" @submit.prevent="submitOverride">
      <BaseAlert v-if="saveError" variant="error" :message="saveError" />
      <div class="grid grid-cols-2 gap-3">
        <BaseInput v-model="form.provider" name="provider" required :label="$t('settings.pricing.fieldProvider')" />
        <BaseInput v-model="form.model" name="model" required :label="$t('settings.pricing.fieldModel')" />
        <BaseInput v-model="form.input" name="input" type="number" min="0" step="any" required :label="$t('settings.pricing.fieldInputPrice')" />
        <BaseInput v-model="form.output" name="output" type="number" min="0" step="any" required :label="$t('settings.pricing.fieldOutputPrice')" />
        <BaseInput v-model="form.cacheRead" name="cacheRead" type="number" min="0" step="any" :label="$t('settings.pricing.fieldCacheReadPrice')" />
        <BaseInput v-model="form.cacheWrite" name="cacheWrite" type="number" min="0" step="any" :label="$t('settings.pricing.fieldCacheWritePrice')" />
      </div>
      <div>
        <BaseButton type="submit" size="sm" :disabled="saving">{{ $t('settings.pricing.overrideSave') }}</BaseButton>
      </div>
    </form>

    <form class="flex flex-col gap-3" data-testid="pricing-remove-form" @submit.prevent="submitRemove">
      <BaseAlert v-if="removeError" variant="error" :message="removeError" />
      <span class="text-sm font-medium text-autobot-text-primary">{{ $t('settings.pricing.overrideRemove') }}</span>
      <div class="flex gap-2 items-end">
        <BaseInput v-model="remove.provider" name="removeProvider" :label="$t('settings.pricing.fieldProvider')" />
        <BaseInput v-model="remove.model" name="removeModel" :label="$t('settings.pricing.fieldModel')" />
        <BaseButton type="submit" variant="error" :disabled="removing">{{ $t('common.delete') }}</BaseButton>
      </div>
    </form>
  </BaseCard>
</template>
