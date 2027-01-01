// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3'
import LedgerSectionState, { type LedgerStateLabels } from './LedgerSectionState.vue'

const LABELS: LedgerStateLabels = {
  loading: 'Loading claims',
  unavailableTitle: "Couldn't read the ledger",
  unavailableBody: (source) => `${source} did not answer.`,
  errorTitle: 'Something went wrong',
}

const meta = {
  title: 'Kit/LedgerSectionState',
  component: LedgerSectionState,
  args: { section: { state: 'ready', rows: ['docs', 'frontend'] }, empty: 'No claims', labels: LABELS },
  render: (args) => ({
    components: { LedgerSectionState },
    setup: () => ({ args }),
    template: `<LedgerSectionState v-bind="args">
      <ul><li v-for="row in args.section.rows" :key="String(row)">{{ row }}</li></ul>
    </LedgerSectionState>`,
  }),
} satisfies Meta<typeof LedgerSectionState>

export default meta
type Story = StoryObj<typeof meta>

export const Ready: Story = {}
export const Empty: Story = { args: { section: { state: 'ready', rows: [] } } }
export const Loading: Story = { args: { section: { state: 'loading', rows: [] } } }
export const Unavailable: Story = { args: { section: { state: 'unavailable', rows: [], source: 'redis' } } }
export const Failed: Story = { args: { section: { state: 'error', rows: [] } } }
