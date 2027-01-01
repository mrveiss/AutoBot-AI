// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3'
import BrandMark from './BrandMark.vue'

const meta = {
  title: 'Kit/BrandMark',
  component: BrandMark,
  args: { size: 40 },
  argTypes: { size: { control: { type: 'number', min: 16, max: 160 } }, label: { control: 'text' } },
} satisfies Meta<typeof BrandMark>

export default meta
type Story = StoryObj<typeof meta>

export const Decorative: Story = {}
export const Labelled: Story = { args: { label: 'AutoBot home' } }
export const Large: Story = { args: { size: 96 } }
