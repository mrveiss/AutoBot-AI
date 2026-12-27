// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { ref } from 'vue'
import type { Meta, StoryObj } from '@storybook/vue3'
import BaseSegmented from './BaseSegmented.vue'
import type { SegmentedOption } from '../types/segmented'

interface Args {
  modelValue: string
  options: SegmentedOption[]
  disabled: boolean
}

const meta: Meta<Args> = {
  title: 'Kit/BaseSegmented',
  component: BaseSegmented as unknown as Meta<Args>['component'],
  args: {
    modelValue: 'force',
    options: [
      { value: 'force', label: 'Force' },
      { value: 'grid', label: 'Grid' },
      { value: 'circular', label: 'Circular' },
    ],
    disabled: false,
  },
  render: (args) => ({
    components: { BaseSegmented },
    setup: () => ({ args, chosen: ref(args.modelValue) }),
    template: '<BaseSegmented v-bind="args" v-model="chosen" aria-label="Layout" />',
  }),
}

export default meta
type Story = StoryObj<Args>

export const Playground: Story = {}
export const Disabled: Story = { args: { disabled: true } }
export const OneOptionDisabled: Story = {
  args: { options: [{ value: 'force', label: 'Force' }, { value: 'grid', label: 'Grid', disabled: true }] },
}
export const NothingChosen: Story = { args: { modelValue: '' } }
