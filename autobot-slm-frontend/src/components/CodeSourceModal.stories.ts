// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import CodeSourceModal from './CodeSourceModal.vue'

const meta = {
  title: 'Code/CodeSourceModal',
  component: CodeSourceModal,
  args: {},
} satisfies Meta<typeof CodeSourceModal>

export default meta
type Story = StoryObj<typeof meta>

export const Assign: Story = {}
export const Edit: Story = {
  args: { currentNodeId: 'node-1', currentRepoPath: 'repo', currentBranch: 'main' },
}
