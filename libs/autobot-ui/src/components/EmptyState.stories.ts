// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3'
import EmptyState from './EmptyState.vue'
import BaseButton from './BaseButton.vue'

const meta = {
  title: 'Kit/EmptyState',
  component: EmptyState,
  args: { title: 'No hosts', description: 'Nothing is registered yet.', compact: false },
  argTypes: { title: { control: 'text' }, description: { control: 'text' }, compact: { control: 'boolean' } },
} satisfies Meta<typeof EmptyState>

export default meta
type Story = StoryObj<typeof meta>

export const Default: Story = {}
export const Compact: Story = { args: { compact: true } }
export const LongText: Story = {
  args: {
    title: 'No hosts match the filters that are applied to this long list of hosts',
    description: 'Change the search, clear a filter or register a host. '.repeat(6),
  },
}
export const WithActions: Story = {
  render: (args) => ({
    components: { EmptyState, BaseButton },
    setup: () => ({ args }),
    template: `<EmptyState v-bind="args">
      <template #actions><BaseButton variant="primary">Register a host</BaseButton></template>
    </EmptyState>`,
  }),
}
