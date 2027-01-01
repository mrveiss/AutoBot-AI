<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  #14847: what the company pays for a tool, and when it renews. Shown to an owner or administrator.
  Only changed fields are sent (the server keeps what is left out), and a failed save keeps what was
  typed. The drawer keys this by company and tool, so a late answer cannot reach another tool's form.
-->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseInput, BaseSelectMenu } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { describeApiError } from '@/composables/llc/apiErrorMessage'
import { COST_PERIODS, isPerSeat, type CostPeriod } from '@/composables/llc/toolText'
import type { components } from '@/types/generated/api'

type ToolCatalogueEntry = components['schemas']['ToolCatalogueEntry']
type ToolOverlayUpdate = components['schemas']['ToolOverlayUpdate']

const props = defineProps<{ companyId: string; entry: ToolCatalogueEntry }>()
const emit = defineEmits<{ (e: 'saved', entry: ToolCatalogueEntry): void }>()
const { t } = useI18n()
const api = useApiClient()

const amount = ref('')
const currency = ref('')
const period = ref('')
const seats = ref('')
const renewal = ref('')
const saving = ref(false)
const saveError = ref('')

function seed(entry: ToolCatalogueEntry): void {
  amount.value = entry.cost?.amount ?? ''
  currency.value = entry.cost?.currency ?? ''
  period.value = entry.cost?.period ?? ''
  seats.value = entry.cost?.seats?.toString() ?? ''
  renewal.value = entry.renewal_date ?? ''
}
watch(() => props.entry, seed, { immediate: true })

const periodOptions = computed(() => [
  { value: '', label: t('llc.toolScreens.noPrice') },
  ...COST_PERIODS.map((value) => ({ value, label: t(`llc.toolScreens.period.${value}`) })),
])

/** Amount, currency and period go together: all three, or none. */
const incomplete = computed(() => {
  const filled = [amount.value.trim(), currency.value.trim(), period.value].filter(Boolean).length
  return filled !== 0 && filled !== 3
})

function draftCost(): ToolOverlayUpdate['cost'] {
  if (!amount.value.trim()) return null
  return {
    amount: amount.value.trim(),
    currency: currency.value.trim().toUpperCase(),
    period: period.value as CostPeriod,
    seats: isPerSeat(period.value) && seats.value.trim() ? Number(seats.value) : null,
  }
}

function sameCost(a: ToolOverlayUpdate['cost'], b: ToolCatalogueEntry['cost']): boolean {
  if (!a || !b) return !a && !b
  return a.amount === b.amount && a.currency === b.currency && a.period === b.period && a.seats === (b.seats ?? null)
}

const changes = computed<ToolOverlayUpdate>(() => {
  const body: ToolOverlayUpdate = {}
  const cost = draftCost()
  if (!sameCost(cost, props.entry.cost)) body.cost = cost
  if ((renewal.value || null) !== (props.entry.renewal_date ?? null)) body.renewal_date = renewal.value || null
  return body
})
const canSave = computed(() => !saving.value && !incomplete.value && Object.keys(changes.value).length > 0)

async function save(): Promise<void> {
  if (!canSave.value) return
  saving.value = true
  saveError.value = ''
  try {
    const name = encodeURIComponent(props.entry.name)
    const saved = await api.put<ToolCatalogueEntry>(`/api/llc/tools/${props.companyId}/${name}`, changes.value)
    emit('saved', saved)
  } catch (err: unknown) {
    saveError.value = describeApiError(err, t('llc.toolScreens.saveFailed'))
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <form class="flex flex-col gap-2" data-testid="tool-cost-form" @submit.prevent="save">
    <BaseInput v-model="amount" inputmode="decimal" :label="t('llc.toolScreens.amount')"
      data-testid="tool-cost-amount" />
    <BaseInput v-model="currency" maxlength="3" :label="t('llc.toolScreens.currency')"
      data-testid="tool-cost-currency" />
    <div data-testid="tool-cost-period">
      <BaseSelectMenu v-model="period" :options="periodOptions" :label="t('llc.toolScreens.periodLabel')" />
    </div>
    <BaseInput v-if="isPerSeat(period)" v-model="seats" type="number" min="0" :label="t('llc.toolScreens.seats')"
      data-testid="tool-cost-seats" />
    <BaseInput v-model="renewal" type="date" :label="t('llc.toolScreens.renewalDate')"
      data-testid="tool-cost-renewal" />
    <p v-if="incomplete" class="m-0 text-sm text-autobot-text-secondary" data-testid="tool-cost-incomplete">
      {{ t('llc.toolScreens.priceIncomplete') }}
    </p>
    <BaseAlert v-if="saveError" variant="error" :message="saveError" data-testid="tool-cost-error" />
    <BaseButton type="submit" variant="primary" :disabled="!canSave" data-testid="tool-cost-save">
      {{ t('common.save') }}
    </BaseButton>
  </form>
</template>
