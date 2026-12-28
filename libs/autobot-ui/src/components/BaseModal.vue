<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BaseModal — canonical modal/dialog for @autobot/ui.

  Promoted from autobot-frontend/src/components/ui/BaseModal.vue (#10750 C2c):
  one implementation of the modal, consumed by both apps. Made theme-agnostic —
  every color / radius / shadow / font / z-index references an `--aui-*`
  semantic token, so each app renders it in its own identity (see
  ../tokens/contract.css).

  Public API is preserved unchanged from the app version:
    props   : modelValue (v-model), title, size (sm|md|lg), width (custom
              px/CSS width overriding size), showClose, closeOnOverlay,
              scrollable, closeLabel, closeOnEsc and locked (#14777), role (dialog|alertdialog)
    slots   : title (rich header, falls back to `title` prop), subtitle (block
              content under the title, #14777), default (body), actions (footer)
    emits   : update:modelValue, close
    attrs   : non-prop attributes land on the role="dialog" element, not the Teleport

  Accessibility (unchanged behavior):
    - role="dialog" (or role="alertdialog" for a confirmation of a destructive action) + aria-modal, labelled/described via generated ids
    - focus trap (Tab / Shift+Tab wrap), initial focus, focus restore on close
    - ESC to close, backdrop click to close (when closeOnOverlay)
    - body scroll lock while open (reference-counted for stacked modals)
    - honors prefers-reduced-motion via token motion values

  Note on i18n: the kit hardcodes no user-facing text beyond a sensible English
  default. The close-button aria-label is the `closeLabel` prop (default
  "Close") — apps pass a translated string (e.g. t('ui.modal.closeDialog')).
-->
<script setup lang="ts">
import { ref, computed, useId, toRef } from 'vue'
import { useFocusTrap } from '../composables/useFocusTrap'
import { useFocusRestore } from '../composables/useFocusRestore'
import { useInitialFocus } from '../composables/useInitialFocus'
import { useBodyScrollLock } from '../composables/useBodyScrollLock'

defineOptions({ inheritAttrs: false })

export type ModalSize = 'sm' | 'md' | 'lg'
export type ModalRole = 'dialog' | 'alertdialog'

interface Props {
  /** v-model binding for modal visibility */
  modelValue: boolean
  /** Modal title (used by the header when the #title slot is not provided) */
  title: string
  /** Modal size: sm (500px), md (900px), lg (1200px) */
  size?: ModalSize
  /**
   * Explicit dialog width — a CSS length string (e.g. "560px", "40rem") or a
   * number treated as pixels. When set it overrides the `size`-derived width;
   * when absent the `size` preset is used. The dialog still never exceeds the
   * viewport (base `width: 90%` keeps it responsive on small screens).
   */
  width?: string | number
  /** Show close button */
  showClose?: boolean
  /** Close on overlay click */
  closeOnOverlay?: boolean
  /** Enable scrollable content */
  scrollable?: boolean
  /** aria-label for the close button (apps pass a translated string) */
  closeLabel?: string
  /**
   * Close on Escape. For a dialog the user must answer, use `locked` instead, which
   * turns off every exit at once (#14777).
   */
  closeOnEsc?: boolean
  /**
   * A dialog the user must answer through its own buttons (a secret shown once, a setup
   * that cannot be abandoned half-way). Turns off overlay click, Escape and the close
   * button together, whatever those props say (#14777).
   */
  locked?: boolean
  /**
   * ARIA role of the dialog element. `alertdialog` is for a confirmation the user must answer
   * (a destructive action); assistive technology announces its content at once. A declared prop,
   * because a `role` passed as an attribute would be overridden by the element's own binding.
   */
  role?: ModalRole
  /**
   * Bottom sheet on narrow screens: below the `sm` breakpoint (640px) the dialog docks to the
   * bottom edge with only its top corners rounded; from `sm` up it is the centred dialog.
   */
  sheet?: boolean
  /**
   * No header and no body padding, for content that is its own chrome (a command palette, #18225).
   * `title` still names the dialog for assistive technology; Escape and the backdrop still close it.
   */
  headless?: boolean
  /** Where the dialog sits: centred, or near the top of the screen. */
  align?: 'center' | 'top'
}

const props = withDefaults(defineProps<Props>(), {
  size: 'md',
  showClose: true,
  closeOnOverlay: true,
  scrollable: true,
  closeLabel: 'Close',
  closeOnEsc: true,
  locked: false,
  role: 'dialog',
  sheet: false,
  headless: false,
  align: 'center',
})

const canOverlayClose = computed(() => props.closeOnOverlay && !props.locked)
const canEscClose = computed(() => props.closeOnEsc && !props.locked)
const canShowClose = computed(() => props.showClose && !props.locked)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  close: []
}>()

// Refs
const dialogRef = ref<HTMLElement | null>(null)
const { onKeydown: onFocusTrapKeydown } = useFocusTrap(dialogRef)

// Save activeElement on open, restore on close — driven by modelValue.
// Fires before onAfterEnter focuses the first focusable, so the saved
// reference is the trigger element (correct).
useFocusRestore(toRef(props, 'modelValue'))
useBodyScrollLock(toRef(props, 'modelValue'))

const { focusFirst } = useInitialFocus(dialogRef)

// Stable unique IDs for ARIA labeling (Vue 3.5+ useId)
const _uid = useId()
const titleId = computed(() => `modal-title-${_uid}`)
const descriptionId = computed(() => `modal-desc-${_uid}`)

const sizeClass = computed(() => {
  switch (props.size) {
    case 'sm':
      return 'aui-dialog-sm'
    case 'lg':
      return 'aui-dialog-lg'
    default:
      return 'aui-dialog-md'
  }
})

// When an explicit `width` is provided, override the size-preset max-width via
// an inline style. Numbers are treated as pixels; strings pass through as-is.
const dialogStyle = computed<Record<string, string> | undefined>(() => {
  if (props.width === undefined || props.width === null || props.width === '') {
    return undefined
  }
  const w = typeof props.width === 'number' ? `${props.width}px` : props.width
  return { maxWidth: w }
})

const handleClose = () => {
  emit('update:modelValue', false)
  emit('close')
}

const handleOverlayClick = () => {
  if (canOverlayClose.value) {
    handleClose()
  }
}

// Focus, restore, and scroll-lock all driven by composables above.
const onAfterEnter = () => focusFirst()
</script>

<template>
  <Teleport to="body">
    <!-- appear: a dialog mounted already open (a parent v-if) fades in too (#14777). -->
    <Transition name="aui-modal-fade" appear @after-enter="onAfterEnter">
      <div
        v-if="modelValue"
        class="aui-dialog-overlay"
        :class="{ 'aui-dialog-overlay-sheet': sheet, 'aui-dialog-overlay-top': align === 'top' }"
        @click="handleOverlayClick"
        @keydown.esc="canEscClose && handleClose()"
      >
        <div
          ref="dialogRef"
          v-bind="$attrs"
          :role="role"
          aria-modal="true"
          :aria-labelledby="headless ? undefined : titleId"
          :aria-label="headless ? title : undefined"
          :aria-describedby="headless ? undefined : descriptionId"
          class="aui-dialog"
          :class="[sizeClass, { 'aui-dialog-scrollable': scrollable }]"
          :style="dialogStyle"
          tabindex="-1"
          @click.stop
          @keydown="onFocusTrapKeydown"
        >
          <!-- Header -->
          <div v-if="!headless" class="aui-dialog-header">
            <div class="aui-dialog-heading">
              <h3 :id="titleId"><slot name="title">{{ title }}</slot></h3>
              <!-- Block content under the title (a subtitle, a status badge): an <h3> may hold
                   only phrasing content, so it lives here, not in the title slot. -->
              <div v-if="$slots.subtitle" class="aui-dialog-subtitle"><slot name="subtitle" /></div>
            </div>
            <button
              v-if="canShowClose"
              class="aui-dialog-close"
              type="button"
              :aria-label="closeLabel"
              @click="handleClose"
            >
              <svg
                class="aui-dialog-close__icon"
                viewBox="0 0 24 24"
                width="16"
                height="16"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <line x1="18" y1="6" x2="6" y2="18" />
                <line x1="6" y1="6" x2="18" y2="18" />
              </svg>
            </button>
          </div>

          <!-- Content -->
          <div :id="descriptionId" :class="headless ? 'aui-dialog-bare' : 'aui-dialog-content'">
            <slot></slot>
          </div>

          <!-- Actions -->
          <div v-if="$slots.actions" class="aui-dialog-actions">
            <slot name="actions"></slot>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
/* Modal overlay */
.aui-dialog-overlay {
  position: fixed;
  inset: 0;
  background: var(--aui-color-overlay);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: var(--aui-z-modal);
  padding: var(--aui-space-4);
}

.aui-dialog-overlay-top {
  align-items: flex-start;
  padding-top: 4rem;
}

/* The top offset comes out of the height, so a low viewport still reaches the dialog's end. */
.aui-dialog-overlay-top .aui-dialog {
  max-height: calc(100vh - 5rem);
}

.aui-dialog-bare {
  min-height: 0;
  overflow-y: auto;
}

/* Modal dialog */
.aui-dialog {
  contain: layout style;
  background: var(--aui-color-surface);
  border-radius: var(--aui-radius-lg);
  width: 90%;
  max-height: 90vh;
  display: flex;
  flex-direction: column;
  box-shadow: var(--aui-shadow-xl);
  font-family: var(--aui-font-sans);
  color: var(--aui-color-text);
}

/* sheet: bottom-docked full-width dialog below the sm breakpoint (640px) */
@media (max-width: 639px) {
  .aui-dialog-overlay-sheet {
    align-items: flex-end;
    padding: 0;
  }

  .aui-dialog-overlay-sheet .aui-dialog {
    width: 100%;
    border-bottom-left-radius: 0;
    border-bottom-right-radius: 0;
  }
}

.aui-dialog-sm {
  max-width: 500px;
}

.aui-dialog-md {
  max-width: 900px;
}

.aui-dialog-lg {
  max-width: 1200px;
}

/* #10750 C2: scroll only .aui-dialog-content, never the whole .aui-dialog
   (overflow on both created a double scrollbar + header/actions scrolling away) */
.aui-dialog-scrollable .aui-dialog-content {
  overflow-y: auto;
}

/* Header */
.aui-dialog-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--aui-space-6);
  border-bottom: 1px solid var(--aui-color-border);
  /* #10882: pin the chrome so only .aui-dialog-content yields space on short
     viewports; default flex-shrink:1 let the header/footer compress and clip. */
  flex-shrink: 0;
}

.aui-dialog-heading {
  min-width: 0;
}

.aui-dialog-subtitle {
  margin-top: var(--aui-space-1);
  font-size: var(--aui-text-sm);
  color: var(--aui-color-text-muted);
}

.aui-dialog-header h3 {
  font-size: var(--aui-text-xl);
  font-weight: var(--aui-font-weight-semibold);
  color: var(--aui-color-text);
  margin: 0;
}

.aui-dialog-close {
  min-width: 2.75rem;
  min-height: 2.75rem;
  border: none;
  background: var(--aui-color-surface-raised);
  border-radius: var(--aui-radius-md);
  color: var(--aui-color-text-muted);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background-color var(--aui-transition), color var(--aui-transition);
}

.aui-dialog-close:hover {
  background: var(--aui-color-surface-sunken);
  color: var(--aui-color-text);
}

.aui-dialog-close:focus-visible {
  outline: var(--aui-focus-ring-width) solid var(--aui-color-focus-ring);
  outline-offset: 2px;
}

.aui-dialog-close__icon {
  display: block;
}

/* Content */
.aui-dialog-content {
  flex: 1;
  min-height: 0;
  padding: var(--aui-space-6);
}

/* Actions */
.aui-dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--aui-space-3);
  padding: var(--aui-space-6);
  border-top: 1px solid var(--aui-color-border);
  /* #10882: keep the footer at full height so its buttons are never clipped. */
  flex-shrink: 0;
}

/* Transitions */
.aui-modal-fade-enter-active,
.aui-modal-fade-leave-active {
  transition: opacity var(--aui-transition);
}

.aui-modal-fade-enter-active .aui-dialog,
.aui-modal-fade-leave-active .aui-dialog {
  transition: transform var(--aui-transition);
}

.aui-modal-fade-enter-from,
.aui-modal-fade-leave-to {
  opacity: 0;
}

.aui-modal-fade-enter-from .aui-dialog,
.aui-modal-fade-leave-to .aui-dialog {
  transform: scale(0.95);
}

@media (prefers-reduced-motion: reduce) {
  .aui-modal-fade-enter-active,
  .aui-modal-fade-leave-active,
  .aui-modal-fade-enter-active .aui-dialog,
  .aui-modal-fade-leave-active .aui-dialog {
    transition: none;
  }
}
</style>
