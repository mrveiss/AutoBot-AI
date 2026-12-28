// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The drop zone (#22365): the panel in each state, and the overlay over a host while files are dragged over it.
import type { Meta, StoryObj } from '@storybook/vue3'
import { onMounted, ref, type ComponentPublicInstance } from 'vue'
import BaseDropZone from './BaseDropZone.vue'

const TEXTS = { title: 'Drop files here', activeTitle: 'Release to upload', hint: 'PDF, CSV or DOCX, up to 10 MB each', browseLabel: 'Browse files', refusalText: () => 'This file was not added.' }

const meta = {
  title: 'Kit/BaseDropZone',
  component: BaseDropZone,
  argTypes: { disabled: { control: 'boolean' }, compact: { control: 'boolean' } },
} as Meta<typeof BaseDropZone>

export default meta
type Story = StoryObj<Record<string, unknown>>

const ICON = `<template #icon><svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M6 3h8l4 4v14H6z" /><path d="M12 11v6M9 14l3-3 3 3" /></svg></template>`

/** A panel with `props`, and with files held over it when `over` is set. */
const panel = (props: Record<string, unknown> = {}, over = false): Story => ({
  render: () => ({
    components: { BaseDropZone },
    setup: () => ({ props: { ...TEXTS, ...props }, zone: over ? heldOver() : ref(null) }),
    template: `<div style="max-width:32rem"><BaseDropZone ref="zone" v-bind="props">${ICON}</BaseDropZone></div>`,
  }),
})

/** Sends the zone the event that files dragged over it send. */
function heldOver() {
  const zone = ref<ComponentPublicInstance | null>(null)
  onMounted(() => {
    const dataTransfer = new DataTransfer()
    dataTransfer.items.add(new File(['x'], 'a.csv'))
    zone.value?.$el.dispatchEvent(new DragEvent('dragenter', { dataTransfer, bubbles: true, cancelable: true }))
  })
  return zone
}

export const Panel: Story = panel()
export const PanelDragOver: Story = panel({}, true)
export const PanelDisabled: Story = panel({ disabled: true })
export const PanelError: Story = panel({ error: 'Error: the upload failed. Try again.' })
export const PanelCompact: Story = panel({ compact: true })

export const OverlayActive: Story = {
  render: () => ({
    components: { BaseDropZone },
    setup: () => ({ texts: { ...TEXTS, title: 'Drop files to attach', activeTitle: undefined }, zone: heldOver() }),
    template: `
      <BaseDropZone ref="zone" variant="overlay" v-bind="texts" style="max-width:32rem">
        ${ICON}
        <textarea aria-label="Message" rows="6" style="width:100%"></textarea>
      </BaseDropZone>`,
  }),
}
