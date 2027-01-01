// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import type { Meta } from '@storybook/vue3'
import { BaseTree } from '@autobot/ui'
import AgentOrgTreeRow from './AgentOrgTreeRow.vue'

const meta = {
  title: 'Agents/AgentOrgTreeRow',
  component: AgentOrgTreeRow,
  tags: ['autodocs'],
} satisfies Meta<typeof AgentOrgTreeRow>

export default meta

export const Manager = {
  args: {
    node: {
      agent_id: 'agent-001',
      name: 'CEO',
      org_role: 'manager',
      title: 'Chief Executive Officer',
      capabilities: 'Strategic planning, agent coordination',
      direct_reports_count: 5,
      children: [],
    },
  },
}

export const Specialist = {
  args: {
    node: {
      agent_id: 'agent-002',
      name: 'SeniorFrontendDeveloper',
      org_role: 'specialist',
      title: 'Senior Frontend Developer',
      capabilities: 'Vue 3, TypeScript, Storybook',
      direct_reports_count: 0,
      children: [],
    },
  },
}

const org = [
  {
    agent_id: 'agent-001',
    name: 'CEO',
    org_role: 'manager',
    title: null,
    capabilities: null,
    direct_reports_count: 1,
    children: [
      {
        agent_id: 'agent-002',
        name: 'SeniorFrontendDeveloper',
        org_role: 'specialist',
        title: null,
        capabilities: null,
        direct_reports_count: 0,
        children: [],
      },
    ],
  },
]

// How the org chart mounts the row: inside the kit BaseTree's `node` slot.
export const InBaseTree = {
  render: () => ({
    components: { BaseTree, AgentOrgTreeRow },
    setup: () => ({
      org,
      expanded: new Set(['agent-001']),
      key: (n: { agent_id: string }) => n.agent_id,
      name: (n: { name: string }) => n.name,
      kids: (n: { children: unknown[] }) => n.children,
    }),
    template: `<BaseTree :items="org" :expanded="expanded" label="Agent hierarchy"
      :get-key="key" :get-label="name" :get-children="kids">
      <template #node="{ item }"><AgentOrgTreeRow :node="item" /></template>
    </BaseTree>`,
  }),
}
