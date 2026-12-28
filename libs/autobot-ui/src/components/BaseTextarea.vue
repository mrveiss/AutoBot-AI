<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BaseTextarea — the multi-line text input (#22022).

  Why not a mode of BaseInput: its type, prefix, suffix and clear button have no meaning on
  several lines, and a textarea has rows and a resize handle instead. Label, hint and error come
  from BaseFormField, so the root is the native <textarea> and every attribute (id, name,
  aria-describedby, aria-invalid, required, placeholder, readonly, listeners) lands on it.

  Kit rules (see BaseButton.vue): `--aui-*` tokens only, no shadows, no text of its own.

    props   : modelValue (v-model), rows, size (sm | md: the minimum height), disabled
    exposes : focus(), blur()
-->
<script setup lang="ts">
import { ref } from 'vue'

export type TextareaSize = 'sm' | 'md'

withDefaults(
  defineProps<{
    modelValue?: string
    rows?: number
    size?: TextareaSize
    disabled?: boolean
  }>(),
  { modelValue: '', rows: 4, size: 'md', disabled: false },
)

const emit = defineEmits<{ 'update:modelValue': [value: string] }>()

const textareaRef = ref<HTMLTextAreaElement>()

function onInput(event: Event): void {
  emit('update:modelValue', (event.target as HTMLTextAreaElement).value)
}

defineExpose({ focus: () => textareaRef.value?.focus(), blur: () => textareaRef.value?.blur() })
</script>

<template>
  <textarea
    ref="textareaRef"
    data-slot="textarea"
    :class="['aui-textarea', `aui-textarea--${size}`]"
    :value="modelValue"
    :rows="rows"
    :disabled="disabled"
    @input="onInput"
  />
</template>

<style scoped>
[data-slot="textarea"] {
  display: block;
  box-sizing: border-box;
  width: 100%;
  min-height: 96px;
  padding: var(--aui-space-2) var(--aui-input-padding-x);
  resize: vertical;
  background: var(--aui-input-bg);
  border: 1px solid var(--aui-input-border);
  border-radius: var(--aui-radius-md);
  /* An app's form reset may draw its own focus ring as a shadow; the ring here is the outline. */
  box-shadow: none;
  color: var(--aui-color-text);
  font-family: var(--aui-font-sans);
  font-size: var(--aui-text-sm);
  line-height: 1.5;
  transition: border-color var(--aui-transition);
}
.aui-textarea--sm {
  min-height: 60px;
}
[data-slot="textarea"]::placeholder {
  color: var(--aui-color-text-muted);
}
[data-slot="textarea"]:hover {
  border-color: var(--aui-color-text-muted);
}
[data-slot="textarea"]:focus {
  border-color: var(--aui-color-primary);
  outline: var(--aui-focus-ring-width) solid var(--aui-color-focus-ring);
  outline-offset: 1px;
}
[data-slot="textarea"]:read-only {
  background: var(--aui-color-surface-sunken);
  border-style: dashed;
}
[data-slot="textarea"]:disabled {
  background: var(--aui-color-surface-sunken);
  border-color: var(--aui-input-border);
  border-style: solid;
  color: var(--aui-color-text-muted);
  opacity: 0.6;
  cursor: not-allowed;
}
[data-slot="textarea"][aria-invalid="true"] {
  border-color: var(--aui-color-error-border);
  border-width: 2px;
}
@media (prefers-reduced-motion: reduce) {
  [data-slot="textarea"] {
    transition: none;
  }
}
</style>
