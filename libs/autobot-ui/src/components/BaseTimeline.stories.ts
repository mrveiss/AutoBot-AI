// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3'
import { ref } from 'vue'
import BaseTimeline from './BaseTimeline.vue'

const meta = {
  title: 'Kit/BaseTimeline',
  component: BaseTimeline,
} as Meta<typeof BaseTimeline>

export default meta
type Story = StoryObj<Record<string, unknown>>

const items = [
  { id: 'a', timestamp: '2026-01-02T09:00:00Z', status: 'success', title: 'Deployed' },
  { id: 'b', timestamp: '2026-01-02T08:00:00Z', status: 'warning', title: 'Queued' },
  { id: 'c', timestamp: '2026-01-01T17:30:00Z', status: 'danger', title: 'Failed' },
]
const formatTime = (ts: string | Date) => new Date(ts).toISOString().slice(0, 16).replace('T', ' ')
const labels = { showDetails: 'Show details', hideDetails: 'Hide details' }

const render = (args: Record<string, unknown>) => ({
  components: { BaseTimeline },
  setup: () => ({ args, items, formatTime, labels, expanded: ref(new Set<string>()) }),
  template: `<BaseTimeline v-model:expanded="expanded" v-bind="args" :items="items" :format-time="formatTime"
      :labels="labels" label="Release events">
    <template #title="{ item }">{{ item.title }}</template>
    <template #details="{ item }">Details for {{ item.title }}</template>
  </BaseTimeline>`,
})

export const Default: Story = { render }
export const GroupedByDay: Story = {
  args: { groupBy: (item: { timestamp: string }) => item.timestamp.slice(0, 10) },
  render,
}
export const Empty: Story = {
  render: () => ({
    components: { BaseTimeline },
    setup: () => ({ formatTime }),
    template: `<BaseTimeline :items="[]" :format-time="formatTime" label="Release events">
      <template #empty>No events</template>
    </BaseTimeline>`,
  }),
}
