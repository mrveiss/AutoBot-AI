// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The one skip link for both apps (#17565, #18225). Visually hidden until focused.
import type { Meta, StoryObj } from '@storybook/vue3'
import SkipLink from './SkipLink.vue'

const meta = {
  title: 'Kit/SkipLink',
  component: SkipLink,
  tags: ['autodocs'],
  argTypes: {
    target: { control: 'text' },
    label: { control: 'text' },
  },
  args: { target: '#main-content', label: 'Skip to main content' },
  // Both targets are rendered so activating the link has somewhere to move focus.
  decorators: [
    (story) => ({
      components: { story },
      template:
        '<div><story /><main id="main-content">Main content</main><nav id="nav">Navigation</nav></div>',
    }),
  ],
} satisfies Meta<typeof SkipLink>

export default meta
type Story = StoryObj<typeof meta>

export const Default: Story = {}

export const CustomTarget: Story = { args: { target: '#nav', label: 'Skip to navigation' } }
