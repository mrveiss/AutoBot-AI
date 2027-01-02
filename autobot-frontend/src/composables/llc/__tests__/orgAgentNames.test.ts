// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #20519: the org chart's renderers (canvas data, tree card, drawer, people list) tell two agents
// of one name apart and say which cannot run.

import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { labelOrgAgents } from '@/composables/llc/agentLabels'
import { buildOrgCanvasGraph } from '@/composables/llc/orgCanvasGraph'
import { buildOrgPeople, groupPeopleByTeam } from '@/composables/llc/orgPeople'

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get: vi.fn(async () => []), post: vi.fn() }) }))

import OrgTreeNode from '@/views/llc/OrgTreeNode.vue'
import CanvasNodeSidebar from '@/components/llc/CanvasNodeSidebar.vue'
import OrgPeopleList from '@/components/llc/OrgPeopleList.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const CANNOT = en.llc.agent.cannotRun

const node = (id: string, title: string, can_run: boolean) => ({
  id, node_id: `n-${id}`, name: 'Alex', title, status: 'idle' as const, adapter_type: 'claude',
  is_human: false, can_run, last_heartbeat: null, budget_spent: 0, budget_total: 0,
  assigned_item_count: 0, parent_id: null, children: [],
})
const person = { ...node('user:1', 'Owner', true), is_human: true, can_run: undefined }
const roots = () => labelOrgAgents([node('alex-1', 'Engineer', true), node('alex-2', 'Analyst', false), person])

describe('org chart agent names (#20519)', () => {
  it('labels same-named agents and leaves a person of that name as they are', () => {
    expect(roots().map((n) => n.name)).toEqual(['Alex — Engineer', 'Alex — Analyst', 'Alex'])
  })

  it('carries the verdict into the canvas data', () => {
    const cards = buildOrgCanvasGraph(roots(), (name) => name).filter((n) => n.type === 'org-person')
    const verdicts = Object.fromEntries(cards.map((c) => [c.id, (c.data as Record<string, unknown>).cannot_run]))
    expect(verdicts).toMatchObject({ 'alex-1': false, 'alex-2': true })
  })

  it('marks only the agent that cannot run on the tree card and in the drawer', () => {
    const [runs, idle] = roots()
    const card = (n: typeof runs) => mount(OrgTreeNode, { props: { node: n }, global: { plugins: [i18n] } })
    expect(card(idle).text()).toContain(CANNOT)
    expect(card(runs).text()).not.toContain(CANNOT)
    const drawer = mount(CanvasNodeSidebar, {
      props: { node: idle, companyId: 'c1', terminating: false, canControl: true },
      global: { plugins: [i18n], stubs: { HandoffModal: true } },
    })
    expect(drawer.get('[data-testid="sidebar-slot-owner"]').text()).toContain(CANNOT)
  })

  it('marks it in the people list too', () => {
    const wrapper = mount(OrgPeopleList, {
      props: {
        groups: groupPeopleByTeam(buildOrgPeople(roots(), []), []),
        counts: { agent: 2, user: 1, contact: 0 },
        hasTeams: false,
      },
      global: { plugins: [i18n] },
    })
    expect(wrapper.text()).toContain('Alex — Analyst')
    expect(wrapper.text().split(CANNOT)).toHaveLength(2)
  })
})
