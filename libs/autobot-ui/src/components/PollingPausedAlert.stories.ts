// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta, StoryObj } from '@storybook/vue3'
import { ref } from 'vue'
import PollingPausedAlert from './PollingPausedAlert.vue'

const meta = {
  title: 'Kit/PollingPausedAlert',
  component: PollingPausedAlert,
  args: {
    poller: { pausedOnErrors: ref(true) },
    message: 'Updates have stopped after repeated errors.',
    retryLabel: 'Retry',
  },
  argTypes: { message: { control: 'text' }, retryLabel: { control: 'text' } },
} satisfies Meta<typeof PollingPausedAlert>

export default meta
type Story = StoryObj<typeof meta>

export const Paused: Story = {}
export const LongText: Story = {
  args: { message: 'Updates have stopped, so the figures on this page are no longer live. '.repeat(4) },
}
