<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  SchedulePickerField — the app's wiring of the shared kit SchedulePicker
  (#18432): supplies the i18n translator and the server preview, which runs
  the same code as the scheduler. This is
  the ONE picker entry point for Routines, the workflow Schedule trigger and
  the automation setup; do not instantiate the kit component directly.
-->
<script setup lang="ts">
import { SchedulePicker, type ScheduleSpec } from '@autobot/ui'
import { computed, onMounted, ref } from 'vue'
import { fetchCompanyTimezone, previewSchedule, useScheduleI18n } from '@/composables/useSchedule'

const props = defineProps<{
  modelValue: ScheduleSpec | null
  /** The company whose default zone a new schedule starts with. */
  companyId?: string
  /** Zones the consumer can actually run (kit `timezones`); default every zone. */
  timezones?: readonly string[]
}>()
const emit = defineEmits<{
  'update:modelValue': [spec: ScheduleSpec]
  'update:valid': [valid: boolean]
}>()

const { translate, locale } = useScheduleI18n()
const companyZone = ref<string>()
const loading = ref(Boolean(props.companyId))
// A new schedule takes the zone when the kit mounts, so it waits; a stored one keeps its own zone.
const ready = computed(() => !loading.value || props.modelValue !== null)

onMounted(async () => {
  if (!props.companyId) return
  if (!ready.value) emit('update:valid', false)
  companyZone.value = await fetchCompanyTimezone(props.companyId)
  loading.value = false
})
</script>

<template>
  <SchedulePicker
    v-if="ready"
    :model-value="modelValue"
    :translate="translate"
    :preview="previewSchedule"
    :locale="locale"
    :company-timezone="companyZone"
    :default-timezone="companyZone ?? 'UTC'"
    :timezones="timezones"
    @update:model-value="emit('update:modelValue', $event)"
    @update:valid="emit('update:valid', $event)"
  />
</template>
