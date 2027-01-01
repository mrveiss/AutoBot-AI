// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3'
import BaseSkeleton from './BaseSkeleton.vue'

const meta = {
  title: 'Kit/BaseSkeleton',
  component: BaseSkeleton,
  args: { shape: 'line', lines: 1 },
  argTypes: {
    shape: { control: 'select', options: ['line', 'block', 'circle'] },
    lines: { control: { type: 'number', min: 1, max: 8 } },
    width: { control: 'text' },
    height: { control: 'text' },
  },
} satisfies Meta<typeof BaseSkeleton>

export default meta
type Story = StoryObj<typeof meta>

export const Line: Story = {}
export const Paragraph: Story = { args: { lines: 4 } }
export const Block: Story = { args: { shape: 'block', height: '120px' } }
export const Circle: Story = { args: { shape: 'circle' } }
