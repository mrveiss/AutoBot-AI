// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import ScheduleModal from './ScheduleModal.vue'

const meta = {
  title: 'Schedules/ScheduleModal',
  component: ScheduleModal,
  args: { show: true, schedule: null, nodes: [{ node_id: 'node-1', hostname: 'node-a' }] },
} satisfies Meta<typeof ScheduleModal>

export default meta
type Story = StoryObj<typeof meta>

export const Create: Story = {}
export const NoNodes: Story = { args: { nodes: [] } }
