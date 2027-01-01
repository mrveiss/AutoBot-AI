// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3'
import BaseSpinner from './BaseSpinner.vue'

const meta = {
  title: 'Kit/BaseSpinner',
  component: BaseSpinner,
  args: { size: 'md', label: 'Loading' },
  argTypes: { size: { control: 'select', options: ['xs', 'sm', 'md', 'lg', 'xl'] }, label: { control: 'text' } },
} satisfies Meta<typeof BaseSpinner>

export default meta
type Story = StoryObj<typeof meta>

export const Medium: Story = {}
export const ExtraSmall: Story = { args: { size: 'xs' } }
export const ExtraLarge: Story = { args: { size: 'xl' } }
/** Beside a visible label the spinner is hidden from assistive tech. */
export const Decorative: Story = { args: { label: undefined } }
