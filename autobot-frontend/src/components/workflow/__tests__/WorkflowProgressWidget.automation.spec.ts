// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The widget reads the 1-based workflow-automation routes and never shows a cancelled run as complete (#21106).

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))

vi.mock('@/services/api', () => ({ apiService: { get, post } }))
vi.mock('@/composables/usePollingJob', () => ({ usePollingJob: () => ({ start: vi.fn(), stop: vi.fn() }) }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn().mockResolvedValue(true) }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() }),
}))

import WorkflowProgressWidget from '../WorkflowProgressWidget.vue'

const STEPS = ['a', 'b', 'c', 'd', 'e'].map((id) => ({ step_id: id, description: `do ${id}`, status: 'pending', step_type: 'command_execution' }))

// detail = /workflow_status/{id}; progress = /workflow_progress/{id} (current_step is 1-based)
const workflow = (over: Record<string, unknown>) => ({
  detail: { name: 'm', total_steps: 5, steps: STEPS },
  progress: { workflow_id: 'wf-1', total_steps: 5, current_step: 1, status: 'running', ...over },
})

async function render(w: ReturnType<typeof workflow>) {
  get.mockImplementation(async (url: string) =>
    url.includes('/workflow_status/') ? { workflow: w.detail } : w.progress)
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const m = mount(WorkflowProgressWidget, {
    props: { workflowId: 'wf-1' },
    global: { plugins: [i18n], stubs: { BaseButton: { template: '<button @click="$emit(\'click\')"><slot /></button>' }, Icon: true } },
  })
  await flushPromises()
  return { m, text: m.find('.progress-text').text(), fill: m.find('.progress-fill').attributes('style') ?? '' }
}

describe('WorkflowProgressWidget on the automation routes (#23002)', () => {
  beforeEach(() => { get.mockReset(); post.mockReset() })

  it('fetches workflow_status and workflow_progress under /workflow-automation', async () => {
    await render(workflow({}))
    const urls = get.mock.calls.map((c) => c[0] as string)
    expect(urls.some((u) => u.endsWith('/workflow-automation/workflow_status/wf-1'))).toBe(true)
    expect(urls.some((u) => u.endsWith('/workflow-automation/workflow_progress/wf-1'))).toBe(true)
    expect(urls.some((u) => /\/workflow\/workflow\//.test(u))).toBe(false)
  })

  it('a 1-based current_step selects steps[current_step - 1]', async () => {
    const r = await render(workflow({ current_step: 3 }))
    expect(r.text).toContain('3/5')
    await r.m.find('.widget-header').trigger('click')
    expect(r.m.find('.step-title').text()).toBe('do c')
    expect(r.m.find('.agent').text()).toBe('command_execution')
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
    post.mockResolvedValue({ success: true })
    const r = await render(workflow({}))
    await r.m.find('.widget-header').trigger('click')
    const cancel = r.m.findAll('.widget-actions button').at(-1)!
    await cancel.trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledTimes(1)
    expect(post.mock.calls[0][0]).toMatch(/\/workflow-automation\/control_workflow$/)
    expect(post.mock.calls[0][1]).toEqual({ workflow_id: 'wf-1', action: 'cancel' })
  })

  it('hides the rows the automation API does not provide', async () => {
    const r = await render(workflow({}))
    await r.m.find('.widget-header').trigger('click')
    expect(r.m.text()).not.toContain('Classification')
    expect(r.m.text()).not.toContain('Agents Involved')
  })
})
