// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #13956: the assignee / reviewer / handoff pickers all read this composable,
// so it is the one place that decides who can be given work.

import { describe, it, expect, beforeEach, vi } from 'vitest'

const get = vi.fn()
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import { useCompanyPeople } from '../useCompanyPeople'

function respond(members: unknown[]): void {
  // String(url): the mock is also called once with no argument between tests,
  // after mockReset clears the implementation.
  get.mockImplementation((url?: string) => {
    if (String(url).includes('/members')) return Promise.resolve({ members, viewer_can_manage: false, viewer_role: 'member', viewer_grantable_roles: [] })
    return Promise.resolve({ nodes: [] })
  })
}

describe('useCompanyPeople and inactive members (#13956)', () => {
  beforeEach(() => { get.mockReset() })

  it('does not offer a deactivated member as an assignee', async () => {
    respond([
      { user_id: 'u1', display_name: 'Ada', role: 'lead', is_active: true },
      { user_id: 'u2', display_name: 'Grace', role: 'member', is_active: false },
    ])
    const { humans, inactiveHumans, load } = useCompanyPeople('c1')
    await load()

    expect(humans.value.map((h) => h.name)).toEqual(['Ada'])
    // Reported, not silently dropped: a shorter list with no explanation reads
    // as "those people are gone from the company", a different claim.
    expect(inactiveHumans.value.map((h) => h.name)).toEqual(['Grace'])
  })

  it('offers everyone when the server omits the field entirely', async () => {
    // A backend that predates this field sends no `is_active`. Treating absent
    // as inactive would empty every picker during a rolling update.
    respond([
      { user_id: 'u1', display_name: 'Ada', role: 'lead' },
      { user_id: 'u2', display_name: 'Grace', role: 'member' },
    ])
    const { humans, inactiveHumans, load } = useCompanyPeople('c1')
    await load()

    expect(humans.value).toHaveLength(2)
    expect(inactiveHumans.value).toHaveLength(0)
  })
})

describe('useCompanyPeople non-envelope members reply (#21096)', () => {
  beforeEach(() => { get.mockReset() })

  it('reads a legacy array reply as a failed load, not an empty company', async () => {
    get.mockImplementation((url?: string) =>
      String(url).includes('/members')
        ? Promise.resolve([{ user_id: 'u1', display_name: 'Ada', role: 'lead' }])
        : Promise.resolve({ nodes: [] }),
    )
    const { humans, viewerCanManage, loadFailed, load } = useCompanyPeople('c1')
    await load()
    expect(loadFailed.value).toBe(true)
    expect(humans.value).toEqual([])
    expect(viewerCanManage.value).toBe(false)
  })
})

describe('useCompanyPeople keeps what did load (#21143)', () => {
  const MEMBERS = {
    members: [{ user_id: 'u1', display_name: 'Ada', role: 'owner' }],
    viewer_can_manage: true, viewer_role: 'owner', viewer_grantable_roles: [],
  }
  const AGENTS = { nodes: [{ node_id: 'n1', name: 'CEO', is_human: false }] }

  function failing(part: '/members' | '/org-chart'): void {
    get.mockImplementation((url?: string) => {
      if (String(url).includes(part)) return Promise.reject(new Error('HTTP 503'))
      return Promise.resolve(String(url).includes('/members') ? MEMBERS : AGENTS)
    })
  }

  it('the members and the verdict, when the org chart fails', async () => {
    failing('/org-chart')
    const { agents, humans, viewerCanManage, loadFailed, isLoading, load } = useCompanyPeople('c1')
    await load()
    expect(humans.value.map((h) => h.name)).toEqual(['Ada'])
    expect(viewerCanManage.value).toBe(true)
    expect(agents.value).toEqual([])
    expect(loadFailed.value).toBe(true)
    expect(isLoading.value).toBe(false)
  })

  it('the agents, when the members fail', async () => {
    failing('/members')
    const { agents, humans, viewerCanManage, loadFailed, load } = useCompanyPeople('c1')
    await load()
    expect(agents.value.map((a) => a.name)).toEqual(['CEO'])
    expect(humans.value).toEqual([])
    expect(viewerCanManage.value).toBe(false)
    expect(loadFailed.value).toBe(true)
  })
})

describe('useCompanyPeople keeps the run verdict on each agent (#20507)', () => {
  beforeEach(() => {
    get.mockReset()
  })

  it('carries can_run, the reason, title and adapter through nested org nodes', async () => {
    const node = (id: string, extra: Record<string, unknown>) => ({ node_id: id, name: id, is_human: false, ...extra })
    get.mockImplementation((url?: string) => {
      if (String(url).includes('/members')) {
        return Promise.resolve({ members: [], viewer_can_manage: false, viewer_role: 'member', viewer_grantable_roles: [] })
      }
      return Promise.resolve({
        nodes: [
          node('ceo', {
            title: 'CEO',
            adapter_type: '',
            can_run: false,
            cannot_run_reason: 'no adapter_config.agent_class configured',
            children: [node('dev', { title: 'Engineer', adapter_type: 'autobot_agent', can_run: true })],
          }),
        ],
      })
    })
    const { agents, load } = useCompanyPeople('c1')
    await load()

    expect(agents.value.map((a) => [a.id, a.can_run, a.cannot_run_reason ?? null, a.title, a.adapter_type])).toEqual([
      ['ceo', false, 'no adapter_config.agent_class configured', 'CEO', ''],
      ['dev', true, null, 'Engineer', 'autobot_agent'],
    ])
  })
})

describe('useCompanyPeople optionText (#20507)', () => {
  it('marks the agent that cannot run, as the pickers render it', async () => {
    get.mockImplementation((url?: string) =>
      Promise.resolve(
        String(url).includes('/members')
          ? { members: [], viewer_can_manage: false, viewer_role: 'member', viewer_grantable_roles: [] }
          : { nodes: [{ node_id: 'n1', name: 'CEO', is_human: false, can_run: false }] },
      ),
    )
    const { agents, optionText, load } = useCompanyPeople('c1')
    await load()

    expect(optionText(agents.value[0], 'Cannot run')).toBe('CEO (Cannot run)')
  })
})
