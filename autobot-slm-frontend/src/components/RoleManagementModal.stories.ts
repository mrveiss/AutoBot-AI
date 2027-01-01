// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import RoleManagementModal from './RoleManagementModal.vue'

const meta = {
  title: 'Nodes/RoleManagementModal',
  component: RoleManagementModal,
  args: { nodeId: 'node-1', hostname: 'node-a' },
} satisfies Meta<typeof RoleManagementModal>

export default meta
type Story = StoryObj<typeof meta>

export const Open: Story = {}
export const LongHostname: Story = { args: { hostname: 'a-very-long-host-name-'.repeat(5) } }
