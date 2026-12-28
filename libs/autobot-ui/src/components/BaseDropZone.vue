<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BaseDropZone -- the one place to drop or pick files (#22365), on top of `useFileDrop`.

    - `panel`: the dashed zone, with a title, a hint and a real "Browse files" button: dropping is never the only way.
      A click anywhere on it opens the picker too; that is an extra for the pointer, the button is the control.
    - `overlay`: wraps its host (the default slot) and covers it only while files are dragged over it. The host has
      its own attach button and calls `open()`, which the slot gets and the component exposes.

  A screen may change from one to the other, to show a chosen file in place of the zone. The focus then moves to the
  first button of what came instead, if it was inside.

  It checks the files and emits them: `files` with those it takes, `refused` with the others and the reason. Upload,
  progress and messages belong to the caller. Every text comes from the app, translated.
-->
<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import BaseButton from './BaseButton.vue'
import { useAnnounce } from '../composables/useAnnounce'
import { useFileDrop, type FileRefusal } from '../composables/useFileDrop'

export type DropZoneVariant = 'panel' | 'overlay'

const props = withDefaults(
  defineProps<{
    variant?: DropZoneVariant
    title: string
    /** The title while files are over the zone; the border alone would say it by looks only. */
    activeTitle?: string
    /** The accepted types and the limit, in words. */
    hint?: string
    /** The name of the `panel` button. */
    browseLabel?: string
    accept?: string
    /** Bytes per file. */
    maxSize?: number
    maxFiles?: number
    multiple?: boolean
    disabled?: boolean
    compact?: boolean
    /** What went wrong, in words; shown in the `panel` only: an overlay's host has its own place for it. */
    error?: string
    /** One refused file in words, for the screen reader. */
    refusalText: (refusal: FileRefusal) => string
  }>(),
  { variant: 'panel', multiple: true, disabled: false, compact: false },
)

const emit = defineEmits<{ files: [files: File[]]; refused: [refusals: FileRefusal[]] }>()

const { announce } = useAnnounce()
const { fileInput, isOver, dropHandlers, onPick, open } = useFileDrop({
  accept: () => props.accept,
  maxSize: () => props.maxSize,
  maxFiles: () => props.maxFiles,
  multiple: () => props.multiple,
  disabled: () => props.disabled,
  onFiles: (files) => emit('files', files),
  onRefused: (refusals) => {
    emit('refused', refusals)
    announce(refusals.map((refusal) => props.refusalText(refusal)).join(' '))
  },
})

const isPanel = computed(() => props.variant === 'panel')
const root = ref<HTMLElement | null>(null)
// Runs before the old content leaves the page: the focused button is still there to be recognised.
watch(isPanel, async () => {
  if (!root.value?.contains(document.activeElement)) return
  await nextTick()
  root.value?.querySelector('button')?.focus()
})
const shownTitle = computed(() => (isOver.value && props.activeTitle) || props.title)
watch(isOver, (over) => { if (over) announce(shownTitle.value) })
// Through the live region that is already there: an alert that appears together with its text is not read by all readers
watch(() => isPanel.value && props.error, (error) => { if (error) announce(error, 'assertive') }, { immediate: true })

const id = useId()
const describedBy = computed(
  () => [props.hint && `${id}-hint`, props.error && `${id}-error`].filter(Boolean).join(' ') || undefined,
)

defineExpose({ open })
</script>

<template>
  <div
    ref="root"
    data-slot="drop-zone"
    class="aui-drop-zone"
    :class="[`aui-drop-zone--${variant}`, { 'aui-drop-zone--over': isOver, 'aui-drop-zone--compact': compact, 'aui-drop-zone--error': !!error }]"
    :role="isPanel ? 'group' : undefined"
    :aria-labelledby="isPanel ? `${id}-title` : undefined"
    :aria-disabled="isPanel && disabled ? 'true' : undefined"
    v-on="dropHandlers"
  >
    <slot v-if="!isPanel" :open="open" />
    <!-- The host stays as it is under the overlay: `disabled` stops the files, not the host's own controls. -->
    <div v-if="isPanel || isOver" data-slot="drop-zone-prompt" :aria-hidden="isPanel ? undefined : 'true'" @click="open">
      <span v-if="$slots.icon" data-slot="drop-zone-icon" aria-hidden="true"><slot name="icon" /></span>
      <span :id="`${id}-title`" data-slot="drop-zone-title">{{ shownTitle }}</span>
      <span v-if="hint" :id="`${id}-hint`" data-slot="drop-zone-hint">{{ hint }}</span>
      <BaseButton v-if="isPanel" variant="secondary" size="sm" :disabled="disabled" :aria-describedby="describedBy" @click.stop="open">
        {{ browseLabel }}
      </BaseButton>
      <span v-if="isPanel && error" :id="`${id}-error`" data-slot="drop-zone-error">{{ error }}</span>
    </div>
    <input ref="fileInput" type="file" hidden :accept="accept" :multiple="multiple" :disabled="disabled" @change="onPick" />
  </div>
</template>

<style scoped>
[data-slot="drop-zone"] {
  position: relative;
}

[data-slot="drop-zone-prompt"] {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--aui-space-2);
  padding: var(--aui-space-5);
  border: 2px dashed var(--aui-color-border-strong);
  border-radius: var(--aui-radius-lg);
  background-color: var(--aui-color-surface-raised);
  color: var(--aui-color-text);
  font-family: var(--aui-font-sans);
  font-size: var(--aui-text-sm);
  text-align: center;
  transition: background-color var(--aui-transition), border-color var(--aui-transition);
}

[data-slot="drop-zone-icon"] {
  display: inline-flex;
}

[data-slot="drop-zone-title"] {
  font-weight: var(--aui-font-weight-semibold);
}

[data-slot="drop-zone-hint"] {
  color: var(--aui-color-text-muted);
  font-size: var(--aui-text-xs);
}

[data-slot="drop-zone-error"] {
  color: var(--aui-color-error-text);
}

.aui-drop-zone--panel:not([aria-disabled='true']) > [data-slot="drop-zone-prompt"] {
  cursor: pointer;
}

/* ---- the overlay covers its host, and the pointer goes through it to the zone ---- */
.aui-drop-zone--overlay > [data-slot="drop-zone-prompt"] {
  position: absolute;
  inset: 0;
  z-index: var(--aui-z-raised);
  gap: var(--aui-space-1);
  padding: var(--aui-space-2);
  overflow: hidden;
  pointer-events: none;
}

.aui-drop-zone--compact > [data-slot="drop-zone-prompt"] {
  gap: var(--aui-space-1);
  padding: var(--aui-space-3);
}

.aui-drop-zone--error > [data-slot="drop-zone-prompt"] {
  border-style: solid;
  border-color: var(--aui-color-error-border);
}

.aui-drop-zone--panel.aui-drop-zone--over > [data-slot="drop-zone-prompt"] {
  border-style: solid;
  border-color: var(--aui-color-primary);
  background-color: var(--aui-color-surface);
}

[data-slot="drop-zone"][aria-disabled='true'] > [data-slot="drop-zone-prompt"] {
  opacity: 0.55;
}

@media (prefers-reduced-motion: reduce) {
  [data-slot="drop-zone-prompt"] {
    transition: none;
  }
}
</style>
