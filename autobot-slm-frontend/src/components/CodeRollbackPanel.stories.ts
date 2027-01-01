// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import CodeRollbackPanel from './CodeRollbackPanel.vue'

const meta = {
  title: 'Code/CodeRollbackPanel',
  component: CodeRollbackPanel,
  args: { disabled: false },
} satisfies Meta<typeof CodeRollbackPanel>

export default meta
type Story = StoryObj<typeof meta>

export const Default: Story = {}
export const Disabled: Story = { args: { disabled: true } }
