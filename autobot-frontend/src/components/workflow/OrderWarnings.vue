<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  OrderWarnings (#24553): what an approver is to know about the order of the steps, worded from the
  backend's codes. Names and references are written by the model: they are rendered as text only.
  A code this page does not know gets the general sentence; an unknown detail is only counted.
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

interface Detail {
  code?: unknown
  step?: unknown
  name?: unknown
  reference?: unknown
  steps?: unknown
  names?: unknown
  more?: unknown
}

const listOf = (value: unknown): unknown[] => (Array.isArray(value) ? value : [])
const leftOut = (count: number): string => t('workflow.builder.planDetailsMore', { count })
const stepOf = (step: unknown): string => t('workflow.builder.planDetailStep', { step: Number(step) })
const taskOf = (name: unknown): string => t('workflow.builder.planDetailTask', { name: String(name) })

/** One unread dependency in words, or null when its code is unknown. */
function worded(detail: unknown): string | null {
  const d = (detail ?? {}) as Detail
  if (d.code === 'cycle') {
    const tasks = [...listOf(d.steps).map(stepOf), ...listOf(d.names).map(taskOf)]
    if (typeof d.more === 'number') tasks.push(leftOut(d.more))
    return t('workflow.builder.planDetailCycle', { tasks: tasks.join(', ') })
  }
  if (d.code !== 'unreadable_reference') return null
  const task = typeof d.step === 'number' ? stepOf(d.step) : taskOf(d.name ?? '')
  if (!d.reference) return t('workflow.builder.planDetailNoReference', { task })
  return t('workflow.builder.planDetailReference', { task, reference: String(d.reference) })
}

function detailsOf(warning: OrderWarning): string[] {
  const given = listOf(warning.details)
  const lines = given.map(worded).filter((line): line is string => line !== null)
  const missing = (warning.more ?? 0) + given.length - lines.length
  return missing > 0 ? [...lines, leftOut(missing)] : lines
}

/** One line for each warning; equal lines (several unknown codes) are said once. */
const lines = computed(() => {
  const said = props.warnings.map((w) => ({
    text: t(ownValue(KEYS, w.code, 'workflow.builder.planOrderWarningUnknown'), { prerequisite: w.prerequisite ?? '' }),
    details: detailsOf(w),
  }))
  return [...new Map(said.map((line) => [JSON.stringify(line), line])).values()]
})
</script>
