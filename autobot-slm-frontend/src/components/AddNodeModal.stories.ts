// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import AddNodeModal from './AddNodeModal.vue'

const meta = {
  title: 'Nodes/AddNodeModal',
  component: AddNodeModal,
  args: { visible: true, mode: 'add' },
} satisfies Meta<typeof AddNodeModal>

export default meta
type Story = StoryObj<typeof meta>

export const Add: Story = {}
export const Edit: Story = {
  args: {
    mode: 'edit',
    existingNode: { node_id: 'node-1', hostname: 'node-a', ip_address: 'node-a.example', roles: ['backend'] },
  },
}
