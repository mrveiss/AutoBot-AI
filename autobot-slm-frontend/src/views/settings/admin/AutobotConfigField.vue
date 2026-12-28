<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * AutobotConfigField - one field of a section of the AutoBot config (#19802), typed from its loaded value:
 * a switch, a number, a text input, or a JSON editor for lists and nested objects.
 *
 * It emits the parsed value, and `validity` when the typed text stops or starts being valid, so the
 * section can refuse to save a half-edited field.
 */

import { BaseInput, BaseSwitch } from '@autobot/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { fieldKind, formatJson, parseJson, parseNumber, type ReadOnlyField } from './autobotConfigSettings'

const props = defineProps<{ name: string; modelValue: unknown; disabled?: boolean; readOnly?: ReadOnlyField }>()
const emit = defineEmits<{
  (e: 'update:modelValue', value: unknown): void
  (e: 'validity', name: string, valid: boolean): void
}>()

const { t } = useI18n()

// The kind is fixed by the value that was loaded, so typing "abc" in a number field cannot change the editor.
const kind = fieldKind(props.modelValue)
const text = ref(kind === 'json' ? formatJson(props.modelValue) : String(props.modelValue))
const error = ref<string | null>(null)

const inputId = computed(() => `autobot-config-${props.name}`)

function report(message: string | null): void {
  error.value = message
  emit('validity', props.name, message === null)
}

function onNumber(next: string): void {
  text.value = next
  const value = parseNumber(next)
  report(value === null ? t('autobotConfigSettings.invalidNumber') : null)
  if (value !== null) emit('update:modelValue', value)
}

function onJson(event: Event): void {
  text.value = (event.target as HTMLTextAreaElement).value
  const parsed = parseJson(text.value)
  report(parsed.ok ? null : t('autobotConfigSettings.invalidJson'))
  if (parsed.ok) emit('update:modelValue', parsed.value)
}
</script>

<template>
  <div class="py-2" :data-test="`field-${name}`">
    <div v-if="readOnly" :data-test="`readonly-${name}`">
      <span class="block text-sm font-medium text-(--aui-color-text) mb-1">{{ name }}</span>
      <pre class="px-3 py-2 border border-(--aui-color-border) rounded-lg font-mono text-sm overflow-auto">{{ formatJson(modelValue) }}</pre>
      <p class="mt-1 text-sm text-(--aui-color-text-muted)">
        {{ t(readOnly.noteKey) }}
        <RouterLink v-if="readOnly.linkTo" :to="readOnly.linkTo" :data-test="`readonly-link-${name}`">
          {{ t('autobotConfigSettings.readOnly.openEditor') }}
        </RouterLink>
      </p>
    </div>
    <div v-else-if="kind === 'boolean'" class="flex items-center justify-between">
      <span class="text-sm text-(--aui-color-text)">{{ name }}</span>
      <BaseSwitch
        :model-value="modelValue as boolean"
        :label="name"
        :disabled="disabled"
        :data-test="`input-${name}`"
        @update:model-value="emit('update:modelValue', $event)"
      />
    </div>
    <BaseInput
      v-else-if="kind === 'number'"
      type="number"
      :label="name"
      :model-value="text"
      :error="error ?? undefined"
      :disabled="disabled"
      :data-test="`input-${name}`"
      @update:model-value="onNumber"
    />
    <BaseInput
      v-else-if="kind === 'string'"
      :label="name"
      :model-value="text"
      :disabled="disabled"
      :data-test="`input-${name}`"
      @update:model-value="(next: string) => { text = next; emit('update:modelValue', next) }"
    />
    <div v-else>
      <label :for="inputId" class="block text-sm font-medium text-(--aui-color-text) mb-1">{{ name }}</label>
      <textarea
        :id="inputId"
        :value="text"
        rows="5"
        :disabled="disabled"
        :aria-invalid="error !== null"
        class="w-full px-3 py-2 border border-(--aui-color-border) rounded-lg font-mono text-sm resize-y"
        :data-test="`input-${name}`"
        @input="onJson"
      ></textarea>
      <p v-if="error" class="mt-1 text-sm text-(--aui-color-error-text)" role="alert">{{ error }}</p>
    </div>
  </div>
</template>
