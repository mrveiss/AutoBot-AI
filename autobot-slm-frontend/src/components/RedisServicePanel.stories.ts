// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import RedisServicePanel from './RedisServicePanel.vue'

const meta = {
  title: 'Services/RedisServicePanel',
  component: RedisServicePanel,
  args: { nodeId: 'node-1', serviceName: 'redis-server' },
} satisfies Meta<typeof RedisServicePanel>

export default meta
type Story = StoryObj<typeof meta>

export const Default: Story = {}
export const NoRoleHolder: Story = { args: { nodeId: undefined } }
