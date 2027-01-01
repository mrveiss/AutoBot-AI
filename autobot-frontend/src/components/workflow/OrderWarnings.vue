<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  OrderWarnings (#24553): what an approver is to know about the order of the steps, worded from the
  backend's codes. `prerequisite` and `details` are written by the model: they are rendered as text only.
  Nothing is rendered for an empty list.
-->
<template>
  <BaseAlert v-for="(line, i) in lines" :key="i" variant="warning" size="compact">
    {{ line.text }}
    <ul v-if="line.details.length" class="list-disc ps-4">
      <li v-for="(detail, n) in line.details" :key="n">{{ detail }}</li>
    </ul>
  </BaseAlert>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, ownValue } from '@autobot/ui'
import type { OrderWarning } from '@/types/workflowTemplates'

const KEYS = {
  prerequisite_not_offered: 'workflow.builder.planPrerequisiteNotOffered',
  dependencies_not_understood: 'workflow.builder.planDependenciesNotUnderstood',
} as const

const props = defineProps<{ warnings: OrderWarning[] }>()
const { t } = useI18n()

const detailsOf = (details: unknown): string[] => {
  if (Array.isArray(details)) return details.map(String)
  return details ? [String(details)] : []
}

/** One line for each warning; equal lines (several unknown codes) are said once. */
const lines = computed(() => {
  const worded = props.warnings.map((w) => ({
    text: t(ownValue(KEYS, w.code, 'workflow.builder.planOrderWarningUnknown'), { prerequisite: w.prerequisite ?? '' }),
    details: detailsOf(w.details),
  }))
  return [...new Map(worded.map((line) => [JSON.stringify(line), line])).values()]
})
</script>
