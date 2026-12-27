<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BaseSegmented — one choice out of a few (2 to 5) that are all in view (#22021): a layout, a depth, a mode.

  Real radio inputs that share a name, so one is chosen at a time, the arrow keys move the choice and Tab
  reaches the group once, all by the browser. Not BaseTabs (switches between panels of content), not BaseChip
  (each chip is on or off by itself), not BaseSelectMenu (more options than fit in a row).

  Name the group with `aria-label`, or with `aria-labelledby` where its label is on screen. The component is
  controlled: after a click it shows what `modelValue` says, so a parent that refuses the change keeps its
  state on screen. While the parent saves, set `aria-busy` and not `disabled`, which would take the focus away.

  Kit rules (see BaseButton.vue): `--aui-*` tokens only, no shadows, no text of its own.

    props : modelValue (v-model), options ({ value, label, disabled? }), disabled (all of them)
    emits : update:modelValue
    slots : option ({ option }) in place of its label, for an icon beside the text
-->
<script setup lang="ts" generic="T extends string">
import { nextTick, ref, useAttrs, useId, warn, watchEffect } from 'vue'
import type { SegmentedOption } from '../types/segmented'

const props = withDefaults(
  defineProps<{
    /** The chosen value; nothing is chosen when it is none of the options. */
    modelValue?: T
    options: readonly SegmentedOption<T>[]
    disabled?: boolean
  }>(),
  { modelValue: undefined, disabled: false },
)

const emit = defineEmits<{ 'update:modelValue': [value: T] }>()

const attrs = useAttrs()
const name = useId()
const inputs = ref<HTMLInputElement[]>([])

watchEffect(() => {
  if (!attrs['aria-label'] && !attrs['aria-labelledby']) {
    warn('BaseSegmented: give it `aria-label` or `aria-labelledby`, or the group has no accessible name.')
  }
})

async function choose(value: T): Promise<void> {
  emit('update:modelValue', value)
  // The browser has moved the check already, and Vue patches only a prop that changed: put back what the parent kept.
  await nextTick()
  for (const input of inputs.value) input.checked = input.value === props.modelValue
}
</script>

<template>
  <div data-slot="segmented" class="aui-segmented" role="radiogroup">
    <label v-for="option in options" :key="option.value" data-slot="segmented-item">
      <input
        ref="inputs"
        type="radio"
        data-slot="segmented-input"
        :name="name"
        :value="option.value"
        :checked="option.value === modelValue"
        :disabled="disabled || option.disabled"
        @change="choose(option.value)"
      />
      <span data-slot="segmented-label"><slot name="option" :option="option">{{ option.label }}</slot></span>
    </label>
  </div>
</template>

<style scoped>
[data-slot="segmented"] {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 2px;
  max-width: 100%;
  padding: 3px;
  background: var(--aui-color-surface-sunken);
  border: 1px solid var(--aui-color-border);
  border-radius: var(--aui-radius-md);
  font-family: var(--aui-font-sans);
  font-size: var(--aui-text-sm);
}

[data-slot="segmented-item"] {
  position: relative;
  display: inline-flex;
}

/* The input fills its segment: it is the click target and draws the chosen fill and the focus ring. */
[data-slot="segmented-input"] {
  position: absolute;
  inset: 0;
  appearance: none;
  box-sizing: border-box;
  width: 100%;
  height: 100%;
  /* An app's form reset may pad an input, fill it or draw its own ring as a shadow. */
  margin: 0;
  padding: 0;
  background: transparent;
  box-shadow: none;
  border: 1px solid transparent;
  border-radius: var(--aui-radius-sm);
  cursor: pointer;
}
[data-slot="segmented-input"]:checked {
  background: var(--aui-color-surface);
  border-color: var(--aui-color-border);
}
[data-slot="segmented-input"]:focus-visible {
  outline: var(--aui-focus-ring-width) solid var(--aui-color-focus-ring);
  outline-offset: 1px;
}
[data-slot="segmented-input"]:disabled {
  cursor: not-allowed;
}
/* An app's form reset may dim a disabled input and its label too. Only the text is dimmed here, once. */
[data-slot="segmented"] [data-slot="segmented-item"],
[data-slot="segmented"] [data-slot="segmented-input"] {
  opacity: 1;
}

[data-slot="segmented-label"] {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: var(--aui-space-1);
  min-height: 1.875rem;
  padding: 0 0.625rem;
  /* Quieter than the chosen one. The muted text token is too weak on this fill in the dark themes. */
  color: color-mix(in srgb, var(--aui-color-text) 78%, var(--aui-color-surface-sunken));
  font-weight: var(--aui-font-weight-medium);
  pointer-events: none;
  transition: color var(--aui-transition);
}
[data-slot="segmented-input"]:enabled:hover + [data-slot="segmented-label"],
[data-slot="segmented-input"]:checked + [data-slot="segmented-label"] {
  color: var(--aui-color-text);
}
[data-slot="segmented-input"]:checked + [data-slot="segmented-label"] {
  font-weight: var(--aui-font-weight-semibold);
}
[data-slot="segmented-input"]:disabled + [data-slot="segmented-label"] {
  opacity: 0.55;
}

/* Busy: the choice is being saved. The options stay enabled, so the focus stays where it is. */
[data-slot="segmented"][aria-busy="true"] [data-slot="segmented-input"] {
  cursor: progress;
}
[data-slot="segmented"][aria-busy="true"] [data-slot="segmented-input"]:enabled + [data-slot="segmented-label"] {
  opacity: 0.8;
}

@media (prefers-reduced-motion: reduce) {
  [data-slot="segmented-label"] {
    transition: none;
  }
}

/* High-contrast mode drops the fill and paints a transparent border, so only the chosen segment gets an edge. */
@media (forced-colors: active) {
  [data-slot="segmented-input"] {
    border-color: Canvas;
  }
  [data-slot="segmented-input"]:checked {
    border: 2px solid Highlight;
  }
}
</style>
