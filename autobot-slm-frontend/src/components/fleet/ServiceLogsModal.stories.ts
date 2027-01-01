// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import ServiceLogsModal from './ServiceLogsModal.vue'

const meta = {
  title: 'Fleet/ServiceLogsModal',
  component: ServiceLogsModal,
  args: { nodeId: 'node-1', serviceName: 'autobot-backend', lines: 100 },
} satisfies Meta<typeof ServiceLogsModal>

export default meta
type Story = StoryObj<typeof meta>

export const Open: Story = {}
export const Closed: Story = { args: { serviceName: null } }
