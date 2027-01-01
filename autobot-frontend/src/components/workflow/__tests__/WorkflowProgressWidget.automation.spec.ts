// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The widget reads the 1-based workflow-automation routes and never shows a cancelled run as complete (#21106).

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const { call } = vi.hoisted(() => ({ call: vi.fn() }))

vi.mock('@/utils/ApiClient', () => ({ default: { call } }))
vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  usePollingJob: () => ({ start: vi.fn(), stop: vi.fn() }) }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn().mockResolvedValue(true) }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() }),
}))

import WorkflowProgressWidget from '../WorkflowProgressWidget.vue'

const STEPS = ['a', 'b', 'c', 'd', 'e'].map((id) => ({ step_id: id, description: `do ${id}`, status: 'pending' }))

// detail = /workflow_status/{id}; progress = /workflow_progress/{id} (current_step is 1-based)
const workflow = (over: Record<string, unknown>) => ({
  detail: { name: 'm', total_steps: 5, steps: STEPS, started_at: '2026-12-10T10:00:00', completed_at: null, is_paused: false, is_cancelled: false },
  progress: { workflow_id: 'wf-1', total_steps: 5, current_step: 1, status: 'running', ...over },
})

// /workflow_progress always sends current_step_info (the step plus its agent_type)
const info = (n: number, agent = 'shell_agent') => ({ current_step_info: { ...STEPS[n - 1], agent_type: agent } })

// The stub declares no emits, like the real BaseButton: the caller's @click falls through to the
// native <button> once. A stub that also $emit('click')s fires the handler twice.
async function render(w: ReturnType<typeof workflow>) {
  call.mockImplementation(async (_method: string, key: string) =>
    key.includes('/workflow_status/') ? { workflow: w.detail } : w.progress)
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const m = mount(WorkflowProgressWidget, {
    props: { workflowId: 'wf-1' },
    global: { plugins: [i18n], stubs: { BaseButton: { template: '<button><slot /></button>' }, Icon: true } },
  })
  await flushPromises()
  return { m, text: m.find('.progress-text').text(), fill: m.find('.progress-fill').attributes('style') ?? '' }
}

describe('WorkflowProgressWidget on the automation routes (#23002)', () => {
  beforeEach(() => { call.mockReset() })

  it('fetches workflow_status and workflow_progress under /workflow-automation', async () => {
    await render(workflow({}))
    const path = { workflow_id: 'wf-1' }
    expect(call).toHaveBeenCalledWith('get', '/api/workflow-automation/workflow_status/{workflow_id}', { path })
    expect(call).toHaveBeenCalledWith('get', '/api/workflow-automation/workflow_progress/{workflow_id}', { path })
    expect(call.mock.calls.some((c) => /\/workflow\/workflow\//.test(c[1] as string))).toBe(false)
  })

  it('a 1-based current_step selects steps[current_step - 1]', async () => {
    const r = await render(workflow({ current_step: 3, ...info(3) }))
    expect(r.text).toContain('3/5')
    await r.m.find('.widget-header').trigger('click')
    expect(r.m.find('.step-title').text()).toBe('do c')
    expect(r.m.find('.agent').text()).toBe('shell_agent')
  })

  it('without current_step_info the step comes from steps and the agent shows Unknown', async () => {
    const r = await render(workflow({ current_step: 3 }))
    await r.m.find('.widget-header').trigger('click')
    expect(r.m.find('.step-title').text()).toBe('do c')
    expect(r.m.find('.agent').text()).toBe(en.common.unknown)
  })

  it('a finished run (current_step == total_steps + completed_at) is 5/5 at 100%', async () => {
    const w = workflow({ current_step: 5, status: 'completed' })
    w.detail.completed_at = '2026-12-10T10:05:00'
    const r = await render(w)
    expect(r.text).toContain('5/5')
    expect(r.fill).toContain('width: 100%')
  })

  it('an empty workflow shows 0/0 without crashing', async () => {
    const w = workflow({ total_steps: 0, current_step: 1 })
    w.detail.total_steps = 0
    w.detail.steps = []
    const r = await render(w)
    expect(r.text).toContain('0/0')
    expect(r.fill).toContain('width: 0%')
  })

  it('a paused run shows the step reached, no 100% bar', async () => {
    const r = await render(workflow({ current_step: 3, status: 'paused', is_paused: true, ...info(3) }))
    expect(r.text).toContain('3/5')
    expect(r.fill).toContain('width: 40%')
  })

  it('a completed run is 5/5 at 100%', async () => {
    const r = await render(workflow({ current_step: 5, status: 'completed' }))
    expect(r.text).toContain('5/5')
    expect(r.fill).toContain('width: 100%')
  })

  it('a cancelled run shows the step reached, no 100% bar', async () => {
    const r = await render(workflow({ current_step: 2, status: 'cancelled' }))
    expect(r.text).toContain('2/5')
    expect(r.fill).toContain('width: 20%')
  })

  it('cancel posts action cancel to /control_workflow', async () => {
    const r = await render(workflow({}))
    await r.m.find('.widget-header').trigger('click')
    const cancel = r.m.findAll('.widget-actions button').at(-1)!
    await cancel.trigger('click')
    await flushPromises()
    const posts = call.mock.calls.filter((c) => c[0] === 'post')
    expect(posts).toHaveLength(1)
    expect(posts[0][1]).toBe('/api/workflow-automation/control_workflow')
    expect(posts[0][2]).toEqual({ body: { workflow_id: 'wf-1', action: 'cancel' } })
  })

  it('hides the rows the automation API does not provide', async () => {
    const r = await render(workflow({}))
    await r.m.find('.widget-header').trigger('click')
    expect(r.m.text()).not.toContain('Classification')
    expect(r.m.text()).not.toContain('Agents Involved')
  })
})
