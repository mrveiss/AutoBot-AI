<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  #18432: the company's default time zone, which new schedules start with. The server says
  whether the viewer may change it (the company's owner).
-->
<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseCard, listZones } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'

const props = defineProps<{ companyId: string }>()
const { t } = useI18n()
const api = useApiClient()
const id = useId()

const zone = ref('')
const canEdit = ref(false)
const saving = ref(false)
const problem = ref<'' | 'loadFailed' | 'saveFailed'>('')
const saved = ref(false)
const zones = computed(() => listZones('UTC', zone.value))

async function load(): Promise<void> {
  const asked = props.companyId
  zone.value = ''
  canEdit.value = false
  problem.value = ''
  saved.value = false
  try {
    const row = await api.get<{ timezone: string; can_edit: boolean }>(`/api/llc/companies/${asked}/timezone`)
    if (asked !== props.companyId) return
    zone.value = row.timezone
    canEdit.value = row.can_edit
  } catch {
    if (asked === props.companyId) problem.value = 'loadFailed'
  }
}

async function save(): Promise<void> {
  const asked = props.companyId
  saving.value = true
  problem.value = ''
  saved.value = false
  try {
    await api.put(`/api/llc/companies/${asked}/timezone`, { timezone: zone.value })
    if (asked === props.companyId) saved.value = true
  } catch {
    if (asked === props.companyId) problem.value = 'saveFailed'
  } finally {
    saving.value = false
  }
}

watch(() => props.companyId, load, { immediate: true })
</script>

<template>
  <BaseCard :title="t('llcSettings.timezone.title')" :subtitle="t('llcSettings.timezone.intro')" data-testid="company-timezone">
    <div class="flex flex-col gap-3">
      <BaseAlert v-if="problem" variant="error">{{ t(`llcSettings.timezone.${problem}`) }}</BaseAlert>
      <label class="text-autobot-text-secondary" :for="id">{{ t('schedule.timezone') }}</label>
      <select :id="id" v-model="zone" class="rounded border border-autobot-border bg-autobot-bg-secondary p-2 text-autobot-text-primary" :disabled="!canEdit">
        <option v-for="name in zones" :key="name" :value="name">{{ name }}</option>
      </select>
      <div v-if="canEdit" class="flex items-center gap-3">
        <BaseButton variant="primary" :disabled="saving || !zone" @click="save">{{ t('common.save') }}</BaseButton>
        <span v-if="saved" role="status" class="text-autobot-text-secondary">{{ t('llcSettings.timezone.saved') }}</span>
      </div>
    </div>
  </BaseCard>
</template>
