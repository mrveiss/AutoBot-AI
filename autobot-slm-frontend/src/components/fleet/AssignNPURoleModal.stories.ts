// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import AssignNPURoleModal from './AssignNPURoleModal.vue'
import type { SLMNode } from '@/types/slm'

const NODE: SLMNode = {
  node_id: 'node-1',
  hostname: 'node-a',
  ip_address: 'node-a.example',
  status: 'online',
  roles: ['backend'],
  health: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const meta = {
  title: 'Fleet/AssignNPURoleModal',
  component: AssignNPURoleModal,
  args: { visible: true, availableNodes: [NODE] },
} satisfies Meta<typeof AssignNPURoleModal>

export default meta
type Story = StoryObj<typeof meta>

export const Open: Story = {}
export const NoNodes: Story = { args: { availableNodes: [] } }
