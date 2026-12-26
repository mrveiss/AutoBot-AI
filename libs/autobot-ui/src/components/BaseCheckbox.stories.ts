// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The checkbox (#22022): every state, a "select all" that goes through the mixed state, and the
// field label and error it takes from BaseFormField.
import type { Meta, StoryObj } from '@storybook/vue3'
import { computed, ref } from 'vue'
import BaseCheckbox from './BaseCheckbox.vue'
import BaseFormField from './BaseFormField.vue'

const meta = {
  title: 'Kit/BaseCheckbox',
  component: BaseCheckbox,
  argTypes: {
    modelValue: { control: 'boolean' },
    indeterminate: { control: 'boolean' },
    disabled: { control: 'boolean' },
  },
} as Meta<typeof BaseCheckbox>

export default meta
type Story = StoryObj<Record<string, unknown>>

export const Playground: Story = {
  render: () => ({
    components: { BaseCheckbox },
    setup: () => ({ value: ref(false) }),
    template: '<BaseCheckbox v-model="value">Notify on failure</BaseCheckbox>',
  }),
}

export const States: Story = {
  render: () => ({
    components: { BaseCheckbox },
    template: `
      <div style="display:grid;gap:0.5rem">
        <BaseCheckbox>Unchecked</BaseCheckbox>
        <BaseCheckbox model-value>Checked</BaseCheckbox>
        <BaseCheckbox indeterminate>Partly selected</BaseCheckbox>
        <BaseCheckbox disabled>Disabled</BaseCheckbox>
        <BaseCheckbox disabled model-value>Disabled, checked</BaseCheckbox>
        <BaseCheckbox aria-invalid="true">Invalid</BaseCheckbox>
        <BaseCheckbox aria-label="No visible label" />
      </div>`,
  }),
}

export const SelectAll: Story = {
  render: () => ({
    components: { BaseCheckbox },
    setup() {
      const rows = ref([
        { name: 'Read', on: true },
        { name: 'Write', on: false },
        { name: 'Run', on: false },
      ])
      const count = computed(() => rows.value.filter((row) => row.on).length)
      const setAll = (on: boolean) => rows.value.forEach((row) => (row.on = on))
      return { rows, count, setAll }
    },
    template: `
      <div style="display:grid">
        <BaseCheckbox :model-value="count === rows.length" :indeterminate="count > 0 && count < rows.length"
          @update:model-value="setAll">All permissions</BaseCheckbox>
        <BaseCheckbox v-for="row in rows" :key="row.name" v-model="row.on">{{ row.name }}</BaseCheckbox>
      </div>`,
  }),
}

export const InFormField: Story = {
  render: () => ({
    components: { BaseCheckbox, BaseFormField },
    setup: () => ({ value: ref(false) }),
    template: `
      <BaseFormField label="Shell access" error="Required to enable the shell" required
        v-slot="{ id, describedBy, invalid, required }">
        <BaseCheckbox :id="id" v-model="value" :aria-describedby="describedBy" :aria-invalid="invalid" :required="required" />
      </BaseFormField>`,
  }),
}
