// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3'
import { ref } from 'vue'
import BaseTree from './BaseTree.vue'

const meta = {
  title: 'Kit/BaseTree',
  component: BaseTree,
} as Meta<typeof BaseTree>

export default meta
type Story = StoryObj<Record<string, unknown>>

const items = [
  {
    id: 'src',
    label: 'src',
    children: [
      { id: 'src/main.ts', label: 'main.ts' },
      { id: 'src/ui', label: 'ui', children: [{ id: 'src/ui/Tree.vue', label: 'Tree.vue' }] },
    ],
  },
  { id: 'README', label: 'README.md' },
]

const render = (args: Record<string, unknown>) => ({
  components: { BaseTree },
  setup: () => ({ args, items, expanded: ref(new Set(['src'])), selected: ref<string | null>(null) }),
  template: `<BaseTree v-model:expanded="expanded" v-model:selected="selected" v-bind="args"
    :items="items" label="Project files" />`,
})

export const Default: Story = { render }

export const CustomRows: Story = {
  render: (args) => ({
    components: { BaseTree },
    // Rows with buttons give their own name, or the buttons' names are read as part of the row's.
    setup: () => ({ args, items, expanded: ref(new Set(['src', 'src/ui'])), name: (item: { label: string }) => item.label }),
    template: `<BaseTree v-model:expanded="expanded" v-bind="args" :items="items" :get-name="name" label="Project files">
      <template #icon="{ hasChildren }">{{ hasChildren ? 'D' : 'F' }}</template>
      <template #actions="{ item }"><button type="button">{{ item.id.length }}</button></template>
    </BaseTree>`,
  }),
}

export const Empty: Story = {
  render: () => ({
    components: { BaseTree },
    template: `<BaseTree :items="[]" label="Project files"><template #empty>Nothing here yet</template></BaseTree>`,
  }),
}
