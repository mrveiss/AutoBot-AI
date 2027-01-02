// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #20519: the heartbeat monitor, the cost dashboard and the agent ledger tell two agents of one
// name apart, mark the one the server says cannot run, and name an agent that is no longer listed
// by its id, said as such.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const rawRequest = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post: vi.fn(), patch: vi.fn() }) }))
vi.mock('@/utils/ApiClient', () => ({ default: { rawRequest: (url: string) => rawRequest(url) } }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api' }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))
vi.mock('vue-router', () => ({ useRoute: () => ({ params: { companyId: 'c1' }, query: {} }) }))

import HeartbeatMonitor from '../HeartbeatMonitor.vue'
import CostDashboard from '../CostDashboard.vue'
import AgentLedgerView from '../AgentLedgerView.vue'
import { labelOrgAgents } from '@/composables/llc/agentLabels'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const CANNOT = en.llc.agent.cannotRun
const NAMED = 'Alex — Engineer'
const IDLE = 'Alex — Analyst'
const GONE = en.llc.agent.notListed.replace('{id}', 'ghost-9')

const agent = (id: string, title: string, can_run: boolean) => ({
  id, org_node_id: `n-${id}`, name: 'Alex', title, can_run, heartbeat_enabled: true,
})
const AGENTS = [agent('alex-1', 'Engineer', true), agent('alex-2', 'Analyst', false)]
const budget = (agent_id: string) => ({
  agent_id, budget_mode: 'dollars', budget_limit: '10', budget_spent: '1', token_limit: null,
  tokens_spent: 0, remaining: '9', is_over_limit: false, alert_triggered: false, alert_threshold: 0.8,
})
const event = (agent_id: string, cost: number) => ({ id: `e-${agent_id}`, agent_id, cost, created_at: null })

async function mounted(component: object) {
  const wrapper = mount(component, {
    props: { companyId: 'c1' },
    global: { plugins: [i18n], stubs: { BaseModal: true, Icon: true } },
  })
  await flushPromises()
  return wrapper
}

describe('agent names across Company OS views (#20519)', () => {
  beforeEach(() => {
    get.mockReset()
    rawRequest.mockReset()
    get.mockImplementation((url: string) => {
      if (url.includes('/llc/agents')) return Promise.resolve(AGENTS)
      if (url.includes('/cost-events')) return Promise.resolve([event('alex-2', 2), event('ghost-9', 1)])
      if (url.includes('/llc/budget')) return Promise.resolve([budget('alex-1'), budget('alex-2')])
      return Promise.resolve([])
    })
  })

  it('heartbeat monitor: two rows of one name differ, and one says it cannot run', async () => {
    const wrapper = await mounted(HeartbeatMonitor)
    const [first, second] = wrapper.findAll('.agent-name').map((c) => c.text())
    expect(first).toBe(NAMED)
    expect(second).toContain(IDLE)
    expect(second).toContain(CANNOT)
    wrapper.unmount()
  })

  it('cost dashboard: budgets, the agent filter and the events name the agent', async () => {
    const wrapper = await mounted(CostDashboard)
    const budgets = wrapper.findAll('.budget-agent').map((c) => c.text())
    expect(budgets[0]).toBe(NAMED)
    expect(budgets[1]).toContain(IDLE)
    expect(budgets[1]).toContain(CANNOT)
    expect(wrapper.find('.filter-select').text()).toContain(`${IDLE} (${CANNOT})`)
    const table = wrapper.find('.cost-table').text()
    expect(table).toContain(IDLE)
    expect(table).toContain(GONE)
  })

  it('agent ledger: presence and claims name the agent, any other actor keeps its value', async () => {
    const claim = (agent_id: string, task_id: string) => ({
      scope: `issue:${task_id}`, kind: 'issue', agent_id, task_id, mode: 'exclusive', intent: 'x',
      acquired_at: '', expires_at: '', renewals: 0,
    })
    const presence = (name: string) => ({ kind: 'company_os', tenant_id: 'c1', name, busy: false, last_seen: 0 })
    const bodies: Record<string, unknown> = {
      presence: { agents: [presence('alex-1'), presence('alex-2')] },
      claims: { claims: [claim('alex-1', 't1'), claim('ghost-9', 't2')] },
    }
    rawRequest.mockImplementation((url: string) => {
      const body = bodies[url.split('/coordination/ledger/')[1]] ?? {
        agents: [], claims: [], waiters: [], conflicts: [], activity: [], recipients: [], subscribers: [],
      }
      return Promise.resolve({ status: 200, ok: true, json: async () => body })
    })

    const wrapper = await mounted(AgentLedgerView)
    expect(wrapper.text()).toContain(NAMED)
    expect(wrapper.text()).toContain(`${IDLE} (${CANNOT})`)
    await wrapper.get('[data-testid="ledger-tab-claims"]').trigger('click')
    const claims = wrapper.get('[data-testid="ledger-claims"]').text()
    expect(claims).toContain(NAMED)
    expect(claims).toContain('ghost-9')
    expect(claims).not.toContain(GONE)
  })

  it('two agents of one name and title read the same in the heartbeat list and the org chart', async () => {
    const twins = ['1111', '2222'].map((tail) => ({
      ...agent(`alex-${tail}`, 'Engineer', true),
      org_node_id: `pk-9${tail}0`,
    }))
    get.mockImplementation((url: string) => Promise.resolve(url.includes('/llc/agents') ? twins : []))
    const nodes = twins.map((a) => ({
      id: a.id,
      node_id: a.org_node_id,
      name: a.name,
      title: a.title,
      is_human: false,
    }))

    const wrapper = await mounted(HeartbeatMonitor)
    const listed = wrapper.findAll('.agent-name').map((c) => c.text())
    expect(listed).toEqual(labelOrgAgents(nodes).map((n) => n.name))
    expect(listed).toEqual([`${NAMED} #1110`, `${NAMED} #2220`])
    wrapper.unmount()
  })
})
