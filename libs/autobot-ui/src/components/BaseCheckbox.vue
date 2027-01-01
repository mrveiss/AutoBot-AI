<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BaseCheckbox — one independent on/off choice (#22022).

  A real <input type="checkbox">, so Space, form submission and the "mixed" announcement are the
  browser's own. BaseSwitch is for a setting that applies at once; this is for a choice in a list
  or a form. The default slot is the label (translated by the app) and is clickable. With no slot,
  name it with `aria-label`, or put it inside BaseFormField and bind the `id` it hands out.

  `indeterminate` is for a "select all" whose rows are partly selected. It wins over `modelValue`
  in what is shown. The component is controlled: after a click it shows what the props say, not
  what the browser toggled, so a parent that refuses the change keeps its state on screen.

  class, style and data-* land on the wrapper; every other attribute (id, name, aria-label,
  aria-describedby, aria-invalid, required, listeners) lands on the native input.

  Kit rules (see BaseButton.vue): `--aui-*` tokens only, no shadows, no text of its own.

    props   : modelValue (v-model), indeterminate, disabled
    emits   : update:modelValue, then change with the native event, so a handler reads the new value
    slots   : default (the label)
    exposes : focus(), blur()
-->
<script setup lang="ts">
import { nextTick, ref } from 'vue'
import { useSplitAttrs } from '../composables/useSplitAttrs'
import Icon from './BaseIcon.vue'

defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    modelValue?: boolean
    indeterminate?: boolean
    disabled?: boolean
  }>(),
  { modelValue: false, indeterminate: false, disabled: false },
)

const emit = defineEmits<{ 'update:modelValue': [value: boolean]; change: [event: Event] }>()

const { wrapperAttrs, controlAttrs } = useSplitAttrs()
const inputRef = ref<HTMLInputElement>()

async function onChange(event: Event): Promise<void> {
  emit('update:modelValue', (event.target as HTMLInputElement).checked)
  emit('change', event)
  // A click toggles `checked` and clears `indeterminate` in the DOM. Vue patches only a prop that
  // changed, so put back whatever the parent kept.
  await nextTick()
  if (!inputRef.value) return
  inputRef.value.checked = props.modelValue
  inputRef.value.indeterminate = props.indeterminate
}

defineExpose({ focus: () => inputRef.value?.focus(), blur: () => inputRef.value?.blur() })
</script>

<template>
  <component
    :is="$slots.default ? 'label' : 'span'"
    v-bind="wrapperAttrs()"
    data-slot="checkbox"
    :class="['aui-checkbox', { 'aui-checkbox--disabled': disabled }]"
  >
    <span data-slot="checkbox-box">
      <input
        v-bind="controlAttrs()"
        ref="inputRef"
        type="checkbox"
        data-slot="checkbox-input"
        :checked="modelValue"
        :indeterminate="indeterminate"
        :disabled="disabled"
        @change="onChange"
      />
      <Icon
        data-slot="checkbox-mark"
        :name="indeterminate ? 'checkbox-dash' : 'checkbox-check'"
        :stroke-width="3"
      />
    </span>
    <span v-if="$slots.default" data-slot="checkbox-label"><slot /></span>
  </component>
</template>

<style scoped>
[data-slot="checkbox"] {
  --aui-checkbox-size: 18px;
  display: inline-flex;
  align-items: flex-start;
  gap: 10px;
  padding: 5px 0;
  color: var(--aui-color-text);
  font-family: var(--aui-font-sans);
  font-size: var(--aui-text-sm);
  cursor: pointer;
}
.aui-checkbox--disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

[data-slot="checkbox-box"] {
  position: relative;
  display: inline-grid;
  flex: none;
  place-items: center;
  width: var(--aui-checkbox-size);
  height: var(--aui-checkbox-size);
  margin-top: 1px;
}

[data-slot="checkbox-input"] {
  appearance: none;
  box-sizing: border-box;
  width: 100%;
  height: 100%;
  margin: 0;
  /* An app's reset may pad every input, which would stretch the box. */
  padding: 0;
  background: var(--aui-color-surface);
  border: 1.5px solid var(--aui-color-text-muted);
  border-radius: var(--aui-radius-sm);
  /* An app's form reset may draw its own focus ring as a shadow; the ring here is the outline. */
  box-shadow: none;
  cursor: inherit;
}
/* The click target is 24px, also with no label beside it. */
[data-slot="checkbox-input"]::after {
  content: "";
  position: absolute;
  inset: -3px;
}
/* The wrapper dims; an app rule that dims disabled inputs too would leave the box barely visible. */
[data-slot="checkbox-input"]:disabled {
  opacity: 1;
}
[data-slot="checkbox-input"]:checked,
[data-slot="checkbox-input"]:indeterminate {
  background: var(--aui-color-primary);
  border-color: var(--aui-color-primary);
}
[data-slot="checkbox-input"]:focus-visible {
  outline: var(--aui-focus-ring-width) solid var(--aui-color-focus-ring);
  outline-offset: 1px;
}
[data-slot="checkbox-input"][aria-invalid="true"] {
  border-color: var(--aui-color-error-border);
  border-width: 2px;
}
/* A ticked box is filled. A gap keeps the edge apart from the fill where a theme gives both one colour (mono). */
[data-slot="checkbox-input"][aria-invalid="true"]:checked,
[data-slot="checkbox-input"][aria-invalid="true"]:indeterminate {
  padding: 1px;
  background-clip: content-box;
}

/* Two parts, so that size and `display` win over the icon's own classes in any load order (#24451). */
[data-slot="checkbox"] [data-slot="checkbox-mark"] {
  position: absolute;
  display: none;
  width: 12px;
  height: 12px;
  fill: none;
  stroke: var(--aui-color-primary-contrast);
  stroke-width: 3;
  stroke-linecap: round;
  stroke-linejoin: round;
  pointer-events: none;
}
[data-slot="checkbox-input"]:checked + [data-slot="checkbox-mark"],
[data-slot="checkbox-input"]:indeterminate + [data-slot="checkbox-mark"] {
  display: block;
}

/* High-contrast mode drops the fill, so the mark takes the system text colour. */
@media (forced-colors: active) {
  [data-slot="checkbox"] [data-slot="checkbox-mark"] {
    stroke: CanvasText;
  }
}
</style>
