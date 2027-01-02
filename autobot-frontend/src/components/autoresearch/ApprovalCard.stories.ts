// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform

import type { Meta, StoryObj } from '@storybook/vue3'
import ApprovalCard from './ApprovalCard.vue'

const meta = {
  title: 'Components/AutoResearch/ApprovalCard',
  component: ApprovalCard,
  tags: ['autodocs'],
  argTypes: {
    approval: {
      control: 'object',
      description: 'The approval record id, its risk tier and optional metrics',
    },
  },
} as Meta<typeof ApprovalCard>

export default meta
// #7273: relaxed to StoryObj<Record<string, unknown>> for render-only stories that don't match component props
type Story = StoryObj<Record<string, unknown>>

export const WithMetrics: Story = {
  args: {
    approval: {
      id: 'approval-exp-xyz-456',
      riskTier: 'medium',
      metrics: {
        baseline_val_bpb: 2.4812,
        result_val_bpb: 2.3956,
        improvement: 0.0856,
        improvement_pct: 3.45,
      },
    },
  },
}

export const WithoutMetrics: Story = {
  args: {
    approval: {
      id: 'approval-exp-uvw-012',
      riskTier: 'medium',
    },
  },
}

export const NegativeImprovement: Story = {
  args: {
    approval: {
      id: 'approval-exp-rst-678',
      riskTier: 'medium',
      metrics: {
        baseline_val_bpb: 2.3956,
        result_val_bpb: 2.5100,
        improvement: -0.1144,
        improvement_pct: -4.77,
      },
    },
  },
}

export const MinimalData: Story = {
  args: {
    approval: {
      id: 'approval-exp-min-001',
      riskTier: 'medium',
    },
  },
}

export const HighImprovement: Story = {
  args: {
    approval: {
      id: 'approval-exp-high-999',
      riskTier: 'medium',
      metrics: {
        baseline_val_bpb: 3.1200,
        result_val_bpb: 2.7640,
        improvement: 0.356,
        improvement_pct: 11.41,
      },
    },
  },
}
