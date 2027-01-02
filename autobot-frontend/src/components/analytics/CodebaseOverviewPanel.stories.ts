// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Meta } from '@storybook/vue3';
import type { StoryObj } from '@storybook/vue3';
import CodebaseOverviewPanel from './CodebaseOverviewPanel.vue';

const meta = {
  title: 'Components/Analytics/CodebaseOverviewPanel',
  component: CodebaseOverviewPanel,
  tags: ['autodocs'],
  argTypes: {
    realTimeEnabled: { control: 'boolean' },
    systemOverview: { control: 'object' },
    communicationPatterns: { control: 'object' },
    codeQuality: { control: 'object' },
    performanceMetrics: { control: 'object' },
  },
} as Meta<typeof CodebaseOverviewPanel>;

export default meta;
// #7273: relaxed to StoryObj<Record<string, unknown>> for render-only stories that don't match component props
type Story = StoryObj<Record<string, unknown>>;

export const Default: Story = {
  args: {
    systemOverview: {
      api_requests_total: 4200,
      average_response_time: 180,
      active_connections: 7,
      system_health: 'Healthy',
    },
    communicationPatterns: {
      api_calls_total: 4200,
      average_response_time: 180,
      websocket_events: 35,
      unique_endpoints: 18,
    },
    codeQuality: {
      overall_score: 84,
      testability: 67,
      code_duplicates: 12,
      technical_debt: 8,
    },
    performanceMetrics: {
      efficiency_score: 91,
      memory_percent: 51,
      cpu_usage: 23,
      uptime_seconds: 340,
    },
    realTimeEnabled: true,
  },
};

export const Empty: Story = {
  args: {
    systemOverview: null,
    communicationPatterns: null,
    codeQuality: null,
    performanceMetrics: null,
    realTimeEnabled: false,
  },
};

export const StaticData: Story = {
  args: {
    systemOverview: {
      api_requests_per_minute: 0,
      average_response_time: 0,
      active_connections: 0,
      system_health: 'Unknown',
    },
    communicationPatterns: null,
    codeQuality: {
      overall_score: 55,
      testability: 30,
      code_duplicates: 45,
      technical_debt: 40,
    },
    performanceMetrics: null,
    realTimeEnabled: false,
  },
};
