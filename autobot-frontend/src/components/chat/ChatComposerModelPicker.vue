<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ChatComposerModelPicker -- the per-conversation model and provider choice (#11585): "Auto" or one of the
  live models. A native select on the kit tokens (the Chat mockup's `Model` control); advanced (`.adv`).
-->
<template>
  <label
    class="adv flex max-w-56 shrink-0 flex-wrap items-center gap-2 text-sm text-[var(--aui-color-text-muted)]"
    :title="error ? $t('chat.modelPicker.error') : $t('chat.modelPicker.title')"
  >
    <span>{{ $t('chat.modelPicker.label') }}</span>
    <select
      :value="modelValue"
      class="h-8 min-w-0 cursor-pointer rounded-[var(--aui-radius-md)] border border-[var(--aui-input-border)] bg-[var(--aui-input-bg)] px-2 text-sm text-[var(--aui-color-text)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--aui-color-focus-ring)] disabled:cursor-not-allowed disabled:opacity-55"
      :disabled="disabled"
      :aria-label="$t('chat.modelPicker.label')"
      :aria-describedby="describedBy"
      @focus="onFocus"
      @change="emit('update:modelValue', ($event.target as HTMLSelectElement).value)"
    >
      <option value="">{{ $t('chat.modelPicker.auto') }}</option>
      <option v-for="m in models" :key="m.name" :value="m.name">
        {{ optionLabel(m) }}
      </option>
    </select>
    <span v-if="error" :id="errorId" class="sr-only" role="status">{{ $t('chat.modelPicker.error') }}</span>
    <!-- Visible cue (#23175): not a live region. When shown it is the select's only description, replacing the
         list-failed notice it already implies, so the select is never described by two overlapping sentences. -->
    <span
      v-if="notApplied"
      :id="notAppliedId"
      class="basis-full text-xs text-[var(--aui-color-warning-text)]"
    >{{ $t('chat.modelPicker.notApplied') }}</span>
  </label>
</template>

<script setup lang="ts">
import { computed, useId } from 'vue'
import { useI18n } from 'vue-i18n'

type PickerModel = { name: string; provider?: string; available?: boolean }

const props = defineProps<{
  modelValue: string
  models: PickerModel[]
  disabled?: boolean
  /** Failed model-list fetch (#22896): any truthy value shows the localized notice, never the raw text. */
  error?: string | null
}>()
/**
 * `retry`: the picker was focused while the model list is failed, so the parent refetches (#23175). The parent's
 * fetch joins one already in flight and keeps the error until it settles, so repeated focus neither floods nor flaps.
 */
const emit = defineEmits<{ 'update:modelValue': [value: string]; retry: [] }>()

const { t } = useI18n()
const errorId = useId()
const notAppliedId = useId()

/** A model is chosen but the list failed to load: the choice is not sent (#23175). */
const notApplied = computed(() => Boolean(props.error && props.modelValue))
const describedBy = computed(() => {
  if (!props.error) return undefined
  return notApplied.value ? notAppliedId : errorId
})

function onFocus(): void {
  if (props.error) emit('retry')
}

/** "name · provider", suffixed when the model is flagged unavailable (#22896). */
function optionLabel(m: PickerModel): string {
  const base = m.provider ? `${m.name} · ${m.provider}` : m.name
  return m.available === false ? `${base} (${t('chat.modelPicker.unavailable')})` : base
}
</script>
