// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The multi-line input (#22022): both sizes, the disabled and read-only states, and the field
// label, hint and error it takes from BaseFormField.
import type { Meta, StoryObj } from '@storybook/vue3'
import { ref } from 'vue'
import BaseFormField from './BaseFormField.vue'
import BaseTextarea, { type TextareaSize } from './BaseTextarea.vue'

const SIZES: TextareaSize[] = ['sm', 'md']

const meta = {
  title: 'Kit/BaseTextarea',
  component: BaseTextarea,
  argTypes: {
    size: { control: 'select', options: SIZES },
    rows: { control: 'number' },
    disabled: { control: 'boolean' },
  },
} as Meta<typeof BaseTextarea>

export default meta
type Story = StoryObj<Record<string, unknown>>

const render = (args: Record<string, unknown>) => ({
  components: { BaseTextarea },
  setup: () => ({ args, value: ref(String(args.modelValue ?? '')) }),
  template: '<BaseTextarea v-bind="args" v-model="value" aria-label="Notes" placeholder="Notes for reviewers" />',
})

export const Playground: Story = { args: {}, render }
export const Small: Story = { args: { size: 'sm', rows: 2 }, render }
export const Disabled: Story = { args: { disabled: true, modelValue: 'Locked while the run is active' }, render }
export const Readonly: Story = { args: { readonly: true, modelValue: '3 sources opened' }, render }

export const InFormField: Story = {
  render: () => ({
    components: { BaseFormField, BaseTextarea },
    setup: () => ({ value: ref('') }),
    template: `
      <BaseFormField label="Rejection reason" hint="Shown to the requester" error="Give a reason" required
        v-slot="{ id, describedBy, invalid, required }">
        <BaseTextarea :id="id" v-model="value" :aria-describedby="describedBy" :aria-invalid="invalid" :required="required" />
      </BaseFormField>`,
  }),
}
