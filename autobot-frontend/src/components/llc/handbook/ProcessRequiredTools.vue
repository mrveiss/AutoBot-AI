<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  #14844: the tools a process needs, chosen from the registered tools. Three different answers are kept
  apart: not declared (`null`), needs none (`[]`) and a list. Everyone reads; an owner or administrator
  of the company edits. The parent keys this by process, so another process starts fresh.
-->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseCheckbox, BaseSegmented } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { useApiResource } from '@/composables/useApiResource'
import { describeApiError } from '@/composables/llc/apiErrorMessage'
import { useCompanyMembers } from '@/composables/llc/useCompanyMembers'
import { orgScope } from '@/utils/orgContext'
import type { components } from '@/types/generated/api'

type Process = components['schemas']['ProcessResponse']
type ToolCatalogueEntry = components['schemas']['ToolCatalogueEntry']
type Mode = 'undeclared' | 'none' | 'list'

const props = defineProps<{ companyId: string; processKey: string }>()
const { t } = useI18n()
const api = useApiClient()
const members = useCompanyMembers(api, () => props.companyId)
const { viewerIsCompanyAdmin, errorMessage: standingError } = members

async function read(): Promise<{ declared: string[] | null; registered: string[] }> {
  const [process, entries] = await Promise.all([
    api.get<Process>(
      `/api/llc/company-os/processes/${encodeURIComponent(props.processKey)}`,
      orgScope(props.companyId),
    ),
    api.get<ToolCatalogueEntry[]>(`/api/llc/tools/${props.companyId}`),
  ])
  if (typeof process?.process_key !== 'string' || !Array.isArray(entries)) {
    throw new Error('the process responses have an unexpected shape')
  }
  return { declared: process.required_tools ?? null, registered: entries.map((e) => e.name) }
}
const { data, error, refresh } = useApiResource(read, { keepPreviousData: false })

const mode = ref<Mode>('undeclared')
const chosen = ref<string[]>([])
const saving = ref(false)
const saveError = ref('')

watch(
  () => data.value?.declared,
  (declared) => {
    if (declared === undefined) return
    mode.value = declared === null ? 'undeclared' : declared.length ? 'list' : 'none'
    chosen.value = [...(declared ?? [])]
  },
)
onMounted(() => {
  void refresh()
  void members.load()
})

const modes = computed(() =>
  (['undeclared', 'none', 'list'] as const).map((value) => ({ value, label: t(`llc.toolScreens.declare.${value}`) })),
)
/** Registered tools, plus declared entries the catalogue does not list (a `tool:action` key). */
const choices = computed(() => [...new Set([...(data.value?.registered ?? []), ...chosen.value])].sort())

const draft = computed<string[] | null>(() => {
  if (mode.value === 'undeclared') return null
  return mode.value === 'none' ? [] : [...chosen.value].sort()
})
const changed = computed(() => {
  const saved = data.value?.declared
  return JSON.stringify(draft.value) !== JSON.stringify(saved ? [...saved].sort() : saved)
})
/** "These tools" with none ticked would save "needs none", which is its own choice. */
const canSave = computed(() => !saving.value && changed.value && !(mode.value === 'list' && !chosen.value.length))

function toggle(name: string, on: boolean): void {
  chosen.value = on ? [...chosen.value, name] : chosen.value.filter((n) => n !== name)
}

async function save(): Promise<void> {
  if (!canSave.value || !data.value) return
  saving.value = true
  saveError.value = ''
  try {
    const saved = await api.patch<Process>(
      `/api/llc/company-os/processes/${encodeURIComponent(props.processKey)}`,
      { required_tools: draft.value },
      orgScope(props.companyId),
    )
    data.value = { ...data.value, declared: saved.required_tools ?? null }
  } catch (err: unknown) {
    saveError.value = describeApiError(err, t('llc.toolScreens.saveFailed'))
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="flex flex-col gap-2" data-testid="process-required-tools">
    <h3 class="m-0 text-base text-autobot-text-primary">{{ t('llc.toolScreens.requiredTools') }}</h3>
    <div v-if="error" class="flex flex-col items-start gap-2" data-testid="required-tools-failed">
      <BaseAlert variant="error" :message="describeApiError(error, t('llc.toolScreens.loadFailed'))" />
      <BaseButton variant="secondary" size="sm" data-testid="required-tools-retry" @click="refresh()">
        {{ t('common.retry') }}
      </BaseButton>
    </div>
    <p v-else-if="!data" class="m-0 text-autobot-text-secondary" role="status">{{ t('llc.toolScreens.loading') }}</p>
    <template v-else>
      <p v-if="data.declared === null" class="m-0 text-autobot-text-secondary" data-testid="required-tools-current">
        {{ t('llc.toolScreens.declare.undeclared') }}
      </p>
      <p v-else-if="!data.declared.length" class="m-0 text-autobot-text-secondary" data-testid="required-tools-current">
        {{ t('llc.toolScreens.declare.none') }}
      </p>
      <p v-else class="m-0" data-testid="required-tools-current">{{ data.declared.join(', ') }}</p>

      <BaseAlert v-if="standingError" variant="warning" :message="standingError">
        <template #actions>
          <BaseButton variant="secondary" size="sm" @click="members.load()">{{ t('common.retry') }}</BaseButton>
        </template>
      </BaseAlert>
      <form v-if="viewerIsCompanyAdmin" class="flex flex-col items-start gap-2" data-testid="required-tools-form"
        @submit.prevent="save">
        <BaseSegmented v-model="mode" :options="modes" :disabled="saving"
          :aria-label="t('llc.toolScreens.requiredTools')" />
        <fieldset v-if="mode === 'list'" class="m-0 flex flex-col gap-1 border-0 p-0">
          <legend class="sr-only">{{ t('llc.toolScreens.requiredTools') }}</legend>
          <BaseCheckbox v-for="name in choices" :key="name" :model-value="chosen.includes(name)" :disabled="saving"
            :data-testid="`required-tool-${name}`" @update:model-value="toggle(name, $event)">
            {{ name }}
          </BaseCheckbox>
        </fieldset>
        <BaseAlert v-if="saveError" variant="error" :message="saveError" data-testid="required-tools-error" />
        <BaseButton type="submit" variant="primary" size="sm" :disabled="!canSave" data-testid="required-tools-save">
          {{ t('common.save') }}
        </BaseButton>
      </form>
    </template>
  </div>
</template>
