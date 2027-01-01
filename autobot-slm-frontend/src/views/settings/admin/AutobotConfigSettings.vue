<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * AutobotConfigSettings - admin SLM view of the AutoBot config blob (`GET /api/settings/`), one form section
 * per top-level section (#19802). A save sends only the fields edited in this view since the last load or
 * save; the backend deep-merges them into the stored config, so nothing is merged here and a field changed
 * elsewhere is not reverted. Secrets arrive masked and are never re-sent unless edited.
 */

import { BaseAlert, BaseButton, createLogger, ownValue } from '@autobot/ui'
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useAutobotApi } from '@/composables/useAutobotApi'
import AutobotConfigField from './AutobotConfigField.vue'
import { changedEditableFields, cloneSection, isRecord, readOnlyFor, sectionNames } from './autobotConfigSettings'

const logger = createLogger('AutobotConfigSettings')
const { t, te } = useI18n()
const api = useAutobotApi()

const drafts = ref<Record<string, Record<string, unknown>>>({})
const names = ref<string[]>([])
const invalid = ref<Record<string, string[]>>({})
const generation = ref(0)
const loading = ref(false)
const saving = ref<Record<string, boolean>>({}) // per section: its own request is still in flight
const savedSection = ref<string | null>(null)
const error = ref<string | null>(null)
// Not reactive: the values each section had when loaded or last saved, and how often it was edited.
let baselines: Record<string, Record<string, unknown>> = {}
const edits: Record<string, number> = {}

function messageOf(e: unknown, fallbackKey: string): string {
  return e instanceof Error && e.message ? e.message : t(fallbackKey)
}

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    const config = await api.getSettings()
    names.value = sectionNames(config)
    drafts.value = Object.fromEntries(names.value.map((n) => [n, cloneSection(config[n] as Record<string, unknown>)]))
    baselines = Object.fromEntries(names.value.map((n) => [n, cloneSection(config[n] as Record<string, unknown>)]))
    invalid.value = {}
    generation.value += 1
  } catch (e) {
    logger.error('Failed to load the AutoBot config', e)
    error.value = messageOf(e, 'autobotConfigSettings.failedToLoad')
  } finally {
    loading.value = false
  }
}

async function save(section: string): Promise<void> {
  if (saving.value[section]) return // one save per section at a time, so an older reply cannot replace a newer baseline
  const patch = changedEditableFields(section, ownValue(baselines, section, {}), drafts.value[section])
  if (Object.keys(patch).length === 0) return
  const snapshot = cloneSection(drafts.value[section])
  const sent = { generation: generation.value, edits: ownValue(edits, section, 0), snapshot }
  saving.value = { ...saving.value, [section]: true }
  savedSection.value = null
  error.value = null
  try {
    await api.updateSettings({ [section]: patch })
    if (generation.value === sent.generation) markSaved(section, sent)
  } catch (e) {
    logger.error('Failed to save the AutoBot config section', e)
    error.value = messageOf(e, 'autobotConfigSettings.failedToSave')
  } finally {
    saving.value = { ...saving.value, [section]: false }
  }
}

/** The sent values become the baseline; the section shows as saved only if nothing was edited meanwhile. */
function markSaved(section: string, sent: { edits: number; snapshot: Record<string, unknown> }): void {
  baselines[section] = sent.snapshot
  if (ownValue(edits, section, 0) === sent.edits) savedSection.value = section
}

function setField(section: string, field: string, value: unknown): void {
  edits[section] = ownValue(edits, section, 0) + 1
  savedSection.value = null
  const draft = drafts.value[section]
  if (isRecord(draft)) draft[field] = value
}

function setValidity(section: string, field: string, valid: boolean): void {
  const rest = ownValue(invalid.value, section, []).filter((f) => f !== field)
  invalid.value = { ...invalid.value, [section]: valid ? rest : [...rest, field] }
}

function hasInvalid(section: string): boolean {
  return ownValue(invalid.value, section, []).length > 0
}

function sectionTitle(section: string): string {
  const key = `autobotConfigSettings.sections.${section}`
  return te(key) ? t(key) : section
}

onMounted(load)
</script>

<template>
  <div class="p-6 space-y-6">
    <header>
      <h1 class="text-xl font-semibold text-(--aui-color-text)">{{ $t('autobotConfigSettings.title') }}</h1>
      <p class="text-sm text-(--aui-color-text-muted) mt-1">{{ $t('autobotConfigSettings.description') }}</p>
      <p class="text-sm text-(--aui-color-text-muted) mt-1">{{ $t('autobotConfigSettings.maskedHelp') }}</p>
    </header>

    <BaseAlert v-if="error" variant="error" :message="error" data-test="config-error" />

    <p v-if="loading" class="text-sm text-(--aui-color-text-muted)" data-test="config-loading">
      {{ $t('autobotConfigSettings.loading') }}
    </p>

    <section
      v-for="section in names"
      :key="section"
      class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-(--aui-color-border) p-6"
      :data-test="`section-${section}`"
    >
      <h2 class="text-lg font-semibold text-(--aui-color-text) mb-2">{{ sectionTitle(section) }}</h2>

      <BaseAlert
        v-if="savedSection === section"
        variant="success"
        class="mb-4"
        :message="$t('autobotConfigSettings.saved')"
      />

      <AutobotConfigField
        v-for="field in Object.keys(drafts[section])"
        :key="`${generation}-${field}`"
        :name="field"
        :model-value="drafts[section][field]"
        :read-only="readOnlyFor(section, field)"
        @update:model-value="setField(section, field, $event)"
        @validity="(f: string, ok: boolean) => setValidity(section, f, ok)"
      />

      <div class="mt-6 pt-4 border-t border-(--aui-color-border) flex justify-end">
        <BaseButton
          :data-test="`save-${section}`"
          :disabled="hasInvalid(section) || saving[section]"
          :loading="saving[section]"
          @click="save(section)"
        >
          {{ $t('autobotConfigSettings.save') }}
        </BaseButton>
      </div>
    </section>

    <div v-if="error && !loading && names.length === 0" class="flex justify-end">
      <BaseButton variant="secondary" data-test="reload" @click="load">
        {{ $t('autobotConfigSettings.reload') }}
      </BaseButton>
    </div>
  </div>
</template>
