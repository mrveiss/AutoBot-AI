<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * AutobotConfigSettings - admin SLM view of the AutoBot config blob (`GET /api/settings/`), one form section
 * per top-level section (#19802). A save sends only that section; the backend merges it into the stored
 * config, so nothing is merged here. Secrets arrive masked, and a placeholder sent back unchanged keeps the
 * stored value. Fields another surface owns are recorded in `autobotConfigSettings.ts` and shown as a note.
 */

import { BaseAlert, BaseButton, createLogger } from '@autobot/ui'
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useAutobotApi } from '@/composables/useAutobotApi'
import AutobotConfigField from './AutobotConfigField.vue'
import {
  EDITED_ELSEWHERE,
  cloneSection,
  editableFields,
  isRecord,
  sectionNames,
} from './autobotConfigSettings'

const logger = createLogger('AutobotConfigSettings')
const { t, te } = useI18n()
const api = useAutobotApi()

const drafts = ref<Record<string, Record<string, unknown>>>({})
const names = ref<string[]>([])
const invalid = ref<Record<string, string[]>>({})
const generation = ref(0)
const loading = ref(false)
const savingSection = ref<string | null>(null)
const savedSection = ref<string | null>(null)
const error = ref<string | null>(null)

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
  savingSection.value = section
  savedSection.value = null
  error.value = null
  try {
    await api.updateSettings({ [section]: drafts.value[section] })
    savedSection.value = section
  } catch (e) {
    logger.error('Failed to save the AutoBot config section', e)
    error.value = messageOf(e, 'autobotConfigSettings.failedToSave')
  } finally {
    savingSection.value = null
  }
}

function setField(section: string, field: string, value: unknown): void {
  savedSection.value = null
  const draft = drafts.value[section]
  if (isRecord(draft)) draft[field] = value
}

function setValidity(section: string, field: string, valid: boolean): void {
  const rest = (invalid.value[section] ?? []).filter((f) => f !== field)
  invalid.value = { ...invalid.value, [section]: valid ? rest : [...rest, field] }
}

function hasInvalid(section: string): boolean {
  return (invalid.value[section] ?? []).length > 0
}

function sectionTitle(section: string): string {
  const key = `autobotConfigSettings.sections.${section}`
  return te(key) ? t(key) : section
}

function elsewhere(section: string): Array<{ fields: string; path?: string }> {
  return (EDITED_ELSEWHERE[section] ?? []).map((r) => ({ fields: r.fields.join(', '), path: r.path }))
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

      <p
        v-for="note in elsewhere(section)"
        :key="note.fields"
        class="text-sm text-(--aui-color-text-muted) mb-2"
        :data-test="`elsewhere-${section}`"
      >
        {{
          note.path
            ? $t('autobotConfigSettings.elsewhereSlm', { fields: note.fields, path: note.path })
            : $t('autobotConfigSettings.elsewhereMain', { fields: note.fields })
        }}
      </p>

      <BaseAlert
        v-if="savedSection === section"
        variant="success"
        class="mb-4"
        :message="$t('autobotConfigSettings.saved')"
      />

      <AutobotConfigField
        v-for="field in editableFields(section, drafts[section])"
        :key="`${generation}-${field}`"
        :name="field"
        :model-value="drafts[section][field]"
        @update:model-value="setField(section, field, $event)"
        @validity="(f: string, ok: boolean) => setValidity(section, f, ok)"
      />

      <div class="mt-6 pt-4 border-t border-(--aui-color-border) flex justify-end">
        <BaseButton
          :data-test="`save-${section}`"
          :disabled="hasInvalid(section)"
          :loading="savingSection === section"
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
