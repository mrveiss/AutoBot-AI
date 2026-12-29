// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import type { Meta } from '@storybook/vue3'
import GrafanaDashboard from './GrafanaDashboard.vue'

const meta = {
  title: 'Monitoring/GrafanaDashboard',
  component: GrafanaDashboard,
  tags: ['autodocs'],
  argTypes: {
    uid: { control: 'text' },
    title: { control: 'text' },
    timeRange: { control: 'text' },
    refresh: { control: 'text' },
    showControls: { control: 'boolean' },
  },
} satisfies Meta<typeof GrafanaDashboard>

export default meta

export const Overview = {
  args: {
    uid: 'autobot-overview',
    title: 'AutoBot Overview',
    timeRange: 'now-1h',
    refresh: '30s',
    width: '100%',
    height: 500,
    showControls: true,
  },
}

export const SystemWithoutControls = {
  args: {
    uid: 'autobot-system',
    title: 'AutoBot System Metrics',
    timeRange: 'now-6h',
    refresh: '1m',
    width: '100%',
    height: 500,
    showControls: false,
  },
}

export const NodeMetrics = {
  args: {
    uid: 'autobot-multi-machine',
    title: 'AutoBot Multi-Machine Infrastructure',
    timeRange: 'now-24h',
    refresh: '5m',
    width: '100%',
    height: 600,
    showControls: true,
  },
}
