// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The "Rebuild code graph" action (#21366): click -> POST /index/code -> poll /index/code/status/{task_id}
 * -> done, or failed. The route that builds the graph had no caller; this is the one.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import CodeGraphRebuild from '../CodeGraphRebuild.vue'
import en from '@/i18n/locales/en.json'

const call = vi.fn()
vi.mock('@/utils/ApiClient', () => ({
  default: { call: (method: string, path: string, options?: unknown) => call(method, path, options) },
}))
// The composable reads its strings from the app's i18n instance; hand it the real English catalogue.
vi.mock('@/i18n', async () => {
  const { createI18n: make } = await import('vue-i18n')
  const messages = (await import('@/i18n/locales/en.json')).default
  return { default: make({ legacy: false, locale: 'en', messages: { en: messages } }) }
})

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const withSourceId = (url: string) => `${url}${url.includes('?') ? '&' : '?'}source_id=src-1`

const POST = '/api/knowledge_base/index/code'
const STATUS = '/api/knowledge_base/index/code/status/{task_id}'

function mountAction(scoper: (url: string) => string = withSourceId) {
  return mount(CodeGraphRebuild, {
    props: { withSourceId: scoper },
    global: { plugins: [i18n], stubs: { Icon: true } },
  })
}

/** Answer the POST with a task id and each status poll with the next of `statuses` (the last one repeats). */
function answer(statuses: Array<Record<string, unknown>>) {
  let poll = 0
  call.mockImplementation(async (method: string, path: string) => {
    if (method === 'post' && path === POST) return { status: 'queued', task_id: 'task-1' }
    if (method === 'get' && path === STATUS) return statuses[Math.min(poll++, statuses.length - 1)]
    throw new Error(`unexpected ${method} ${path}`)
  })
}

/**
 * The message `_report_success` (autobot-backend/api/knowledge_code_indexing.py) writes. `useCodeGraphRebuild`
 * reads the partial state from its `(S skipped, F failed)` tail, so that backend format is the contract and
 * autobot-backend/services/knowledge/code_graph_scope_test.py pins the same literal.
 */
const reportedMessage = (success: number, skipped: number, failed: number) =>
  `Successfully indexed ${success} code nodes (${skipped} skipped, ${failed} failed)`

const click = async (wrapper: ReturnType<typeof mountAction>) => {
  await wrapper.find('button').trigger('click')
  await flushPromises()
}

describe('CodeGraphRebuild', () => {
  beforeEach(() => {
    call.mockReset()
    vi.useFakeTimers()
  })
  afterEach(() => vi.useRealTimers())

  it('click POSTs the selected source, polls its task, and reports done', async () => {
    answer([
      { task_id: 'task-1', status: 'running', progress_percent: 40, message: 'Scanning' },
      { task_id: 'task-1', status: 'completed', progress_percent: 100 },
    ])
    const wrapper = mountAction()
    await click(wrapper)

    expect(call).toHaveBeenCalledWith('post', POST, { body: { source_id: 'src-1', force: true } })
    expect(call).toHaveBeenCalledWith('get', STATUS, { path: { task_id: 'task-1' } })
    expect(wrapper.find('button').attributes('disabled')).toBeDefined()
    expect(wrapper.find('progress').attributes('value')).toBe('40')
    expect(wrapper.text()).toContain('Scanning')

    await vi.advanceTimersByTimeAsync(2000)
    await flushPromises()
    expect(wrapper.find('[role="status"]').text()).toContain(en.analytics.codebase.rebuildGraph.done)
    expect(wrapper.find('button').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('progress').exists()).toBe(false)
  })

  it('a task that ends failed shows its error and offers the action again', async () => {
    answer([{ task_id: 'task-1', status: 'failed', error: 'clone path missing' }])
    const wrapper = mountAction()
    await click(wrapper)

    expect(wrapper.find('[role="alert"]').text()).toContain('clone path missing')
    expect(wrapper.find('button').attributes('disabled')).toBeUndefined()
  })

  it('a POST that fails reports it and never polls', async () => {
    call.mockRejectedValue(new Error('500'))
    const wrapper = mountAction()
    await click(wrapper)

    expect(wrapper.find('[role="alert"]').text()).toContain(en.analytics.codebase.rebuildGraph.startFailed)
    expect(call.mock.calls.filter(([, path]) => path === STATUS)).toHaveLength(0)
  })

  it('a status route that keeps failing is reported lost, not left running', async () => {
    call.mockImplementation(async (_method: string, path: string) => {
      if (path === POST) return { task_id: 'task-1' }
      throw new Error('502')
    })
    const wrapper = mountAction()
    await click(wrapper)
    await vi.advanceTimersByTimeAsync(2000 * 6)
    await flushPromises()

    expect(wrapper.find('[role="alert"]').text()).toContain(en.analytics.codebase.rebuildGraph.statusLost)
  })

  it('a not_found status counts toward the lost limit instead of holding the button forever', async () => {
    answer([{ task_id: 'task-1', status: 'not_found' }])
    const wrapper = mountAction()
    await click(wrapper)
    await vi.advanceTimersByTimeAsync(2000 * 6)
    await flushPromises()

    expect(wrapper.find('[role="alert"]').text()).toContain(en.analytics.codebase.rebuildGraph.statusLost)
    expect(wrapper.find('button').attributes('disabled')).toBeUndefined()
  })

  it('a not_found followed by a valid task still recovers to done', async () => {
    answer([
      { task_id: 'task-1', status: 'not_found' },
      { task_id: 'task-1', status: 'completed', message: reportedMessage(9, 0, 0) },
    ])
    const wrapper = mountAction()
    await click(wrapper)
    await vi.advanceTimersByTimeAsync(2000)
    await flushPromises()

    expect(wrapper.find('[role="status"]').text()).toContain(en.analytics.codebase.rebuildGraph.done)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })

  it('a completed build with failed files keeps its message as a warning, distinct from done', async () => {
    const message = reportedMessage(9, 2, 3)
    answer([{ task_id: 'task-1', status: 'completed', message }])
    const wrapper = mountAction()
    await click(wrapper)

    const text = wrapper.find('[role="status"]').text()
    expect(text).toContain(message)
    expect(text).not.toContain(en.analytics.codebase.rebuildGraph.done)
    expect(wrapper.find('[role="status"]').classes()).toContain('text-autobot-warning')
  })

  it('without a selected source it asks for one and sends nothing', async () => {
    const wrapper = mountAction((url) => url)
    await click(wrapper)

    expect(call).not.toHaveBeenCalled()
    expect(wrapper.find('[role="alert"]').text()).toContain(en.analytics.codebase.impact.needsSource)
  })
})
