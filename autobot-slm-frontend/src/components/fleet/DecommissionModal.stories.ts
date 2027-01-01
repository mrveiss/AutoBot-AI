// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import DecommissionModal from './DecommissionModal.vue'

const meta = {
  title: 'Fleet/DecommissionModal',
  component: DecommissionModal,
  args: { node: { node_id: 'node-1', hostname: 'node-a', ip_address: 'node-a.example' } },
} satisfies Meta<typeof DecommissionModal>

export default meta
type Story = StoryObj<typeof meta>

export const Open: Story = {}
