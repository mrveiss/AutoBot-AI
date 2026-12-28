// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Select and start decisions of the runner (#21043): server status on select, newest select wins,
// a start whose refresh failed is reported as unconfirmed.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'
import { useRunnerSelection } from '../useRunnerSelection'
import type { ActiveWorkflow } from '@/composables/useWorkflowBuilder'

const wf = (id: string, started_at?: string) => ({ workflow_id: id, started_at }) as unknown as ActiveWorkflow
const showToast = vi.fn()
const getWorkflowStatus = vi.fn()
const startWorkflow = vi.fn()
const activeWorkflows = ref<ActiveWorkflow[]>([])
const currentWorkflow = ref<ActiveWorkflow | null>(null)
const executingWorkflow = ref(false)

function setup() {
  return useRunnerSelection({
    t: (k) => k, showToast, navigateToRunner: vi.fn(), activeWorkflows, currentWorkflow, executingWorkflow,
    startWorkflow, getWorkflowStatus,
  })
}
const started = (workflow: ActiveWorkflow | null) => ({ started: true, workflow })
/** The builder's read: it displays its answer unless the caller no longer wants it. */
const answers = (reply: (id: string) => Promise<ActiveWorkflow | null>) =>
  getWorkflowStatus.mockImplementation(async (id: string, wanted: () => boolean = () => true) => {
    const read = await reply(id)
    if (read && wanted()) currentWorkflow.value = read
    return read
  })
const errors = () => showToast.mock.calls.filter((c) => c[1] === 'error').map((c) => c[0])

beforeEach(() => {
  vi.clearAllMocks()
  activeWorkflows.value = []
  currentWorkflow.value = null
  executingWorkflow.value = false
})

describe('selectWorkflow', () => {
  it('fetches the status of a listed workflow and shows the server answer', async () => {
    activeWorkflows.value = [wf('a')]
    getWorkflowStatus.mockImplementation(async () => { currentWorkflow.value = wf('a', 'now'); return currentWorkflow.value })
    expect(await setup().selectWorkflow('a')).toBe(true)
    expect(getWorkflowStatus).toHaveBeenCalledWith('a', expect.any(Function))
    expect(currentWorkflow.value?.started_at).toBe('now')
  })

  it('keeps the listed entry and toasts when its status fetch returns null', async () => {
    const listed = wf('a')
    activeWorkflows.value = [listed]
    getWorkflowStatus.mockResolvedValue(null)
    expect(await setup().selectWorkflow('a')).toBe(false)
    expect(currentWorkflow.value?.workflow_id).toBe(listed.workflow_id)
    expect(errors()).toEqual(['workflow.builder.selectFailed'])
  })

  it('toasts select-failed when the status fetch rejects', async () => {
    getWorkflowStatus.mockRejectedValue(new Error('null step'))
    expect(await setup().selectWorkflow('a')).toBe(false)
    expect(errors()).toEqual(['workflow.builder.selectFailed'])
  })

  it('a slow remote lookup does not overwrite a later local select', async () => {
    const b = wf('b')
    activeWorkflows.value = [b]
    const slowA = wf('a')
    let finishA: () => void = () => {}
    answers((id) => (id === 'a' ? new Promise((r) => { finishA = () => r(slowA) }) : Promise.resolve(b)))
    const sel = setup()
    const first = sel.selectWorkflow('a')
    await sel.selectWorkflow('b')
    finishA()
    await first
    expect(currentWorkflow.value?.workflow_id).toBe(b.workflow_id)
  })

  it.each(['another workflow', 'the workflow that was started'])(
    'a slow lookup of %s does not bring back the state from before a start (#21142)', async (which) => {
      const slow = which === 'another workflow' ? 'a' : 'b'
      activeWorkflows.value = [wf('b')]
      const finish: Array<() => void> = []
      answers((id) => (id === slow ? new Promise((r) => { finish.push(() => r(wf(id))) }) : Promise.resolve(wf(id))))
      startWorkflow.mockImplementation(async () => { currentWorkflow.value = wf('b', 'now'); return started(currentWorkflow.value) })
      const sel = setup()
      const lookups = [sel.selectWorkflow(slow), ...(slow === 'a' ? [sel.selectWorkflow('b')] : [])]
      await Promise.all(lookups.slice(1))
      await sel.handleStartWorkflow('b')
      finish.forEach((f) => f())
      await Promise.all(lookups)
      expect(currentWorkflow.value?.started_at).toBe('now')
      expect(errors()).toEqual([])
    })
})

describe('handleStartWorkflow', () => {
  it('toasts success when the refreshed workflow shows started', async () => {
    startWorkflow.mockImplementation(async () => { currentWorkflow.value = wf('a', 'now'); return started(currentWorkflow.value) })
    await setup().handleStartWorkflow('a')
    expect(showToast).toHaveBeenCalledWith('workflow.builder.started', 'success')
  })

  it('reports an unconfirmed start when the refresh left the workflow not started', async () => {
    currentWorkflow.value = wf('a')
    startWorkflow.mockResolvedValue(started(currentWorkflow.value))
    await setup().handleStartWorkflow('a')
    expect(showToast.mock.calls).toEqual([['workflow.builder.startUnconfirmed', 'warning']])
  })

  it('judges the start by its own workflow, whatever is selected by then (#21142)', async () => {
    startWorkflow.mockImplementation(async () => { currentWorkflow.value = wf('b', 'now'); return started(null) })
    await setup().handleStartWorkflow('a')
    expect(showToast.mock.calls).toEqual([['workflow.builder.startUnconfirmed', 'warning']])
  })

  it('refuses a second start of an accepted one until a status was read (#21142)', async () => {
    currentWorkflow.value = wf('a')
    startWorkflow.mockResolvedValue(started(null))
    const sel = setup()
    await sel.handleStartWorkflow('a')
    expect(sel.isStartAccepted('a')).toBe(true)
    await sel.handleStartWorkflow('a')
    expect(startWorkflow).toHaveBeenCalledTimes(1)

    answers(async (id) => wf(id))
    await sel.refreshRunner()
    expect(sel.isStartAccepted('a')).toBe(false)
  })

  it.each(['the select', 'a Refresh'])(
    'an answer to %s from before an unconfirmed start neither shows nor ends it (#21142)', async (which) => {
      activeWorkflows.value = [wf('a')]
      currentWorkflow.value = wf('a')
      let answer: () => void = () => {}
      answers((id) => new Promise((r) => { answer = () => r(wf(id)) }))
      startWorkflow.mockImplementation(async () => { currentWorkflow.value = wf('a', 'now'); return started(null) })
      const sel = setup()
      const before = which === 'the select' ? sel.selectWorkflow('a') : sel.refreshRunner()
      await sel.handleStartWorkflow('a')
      answer()
      await before
      expect(currentWorkflow.value?.started_at).toBe('now')
      expect(sel.isStartAccepted('a')).toBe(true)
      expect(errors()).toEqual([])
    })

  it('reads an unconfirmed start again after a cancel, and nothing else (#21142)', async () => {
    startWorkflow.mockResolvedValue(started(null))
    const sel = setup()
    await sel.rereadUnconfirmed('a')
    expect(getWorkflowStatus).not.toHaveBeenCalled()
    await sel.handleStartWorkflow('a')
    answers(async (id) => wf(id))
    await sel.rereadUnconfirmed('a')
    expect(sel.isStartAccepted('a')).toBe(false)
  })

  it('a cancelled start that is read again does not take the place of a workflow opened meanwhile', async () => {
    startWorkflow.mockResolvedValue(started(null))
    const sel = setup()
    await sel.handleStartWorkflow('a')
    answers(async (id) => wf(id))
    currentWorkflow.value = wf('b')
    await sel.rereadUnconfirmed('a')
    expect(currentWorkflow.value?.workflow_id).toBe('b')
    expect(sel.isStartAccepted('a')).toBe(false)
  })

  it('a refused start leaves Start available', async () => {
    startWorkflow.mockResolvedValue({ started: false, workflow: null })
    const sel = setup()
    await sel.handleStartWorkflow('a')
    expect(errors()).toEqual(['workflow.builder.startFailed'])
    expect(sel.isStartAccepted('a')).toBe(false)
  })

  it('reports a rejected start as unconfirmed, never as silence', async () => {
    startWorkflow.mockRejectedValue(new Error('status payload had a null step'))
    await setup().handleStartWorkflow('a')
    expect(showToast.mock.calls).toEqual([['workflow.builder.startUnconfirmed', 'warning']])
  })

  it('does not start while the company context disagrees (#21520)', async () => {
    const sel = useRunnerSelection({
      t: (k) => k, showToast, navigateToRunner: vi.fn(), activeWorkflows, currentWorkflow, executingWorkflow,
      startWorkflow, getWorkflowStatus, companyAgrees: () => false,
    })
    await sel.handleStartWorkflow('a')
    expect(startWorkflow).not.toHaveBeenCalled()
  })

  it('ignores a second start while one is in flight', async () => {
    executingWorkflow.value = true
    await setup().handleStartWorkflow('a')
    expect(startWorkflow).not.toHaveBeenCalled()
  })
})

describe('refreshRunner (#21142)', () => {
  const loadActive = vi.fn(async () => true)
  const runner = () => useRunnerSelection({
    t: (k) => k, showToast, navigateToRunner: vi.fn(), activeWorkflows, currentWorkflow, executingWorkflow,
    startWorkflow, getWorkflowStatus, loadActive,
  })

  it('reads the workflow on screen as well as the list', async () => {
    currentWorkflow.value = wf('a')
    answers(async (id) => wf(id, 'now'))
    await runner().refreshRunner()
    expect(loadActive).toHaveBeenCalledTimes(1)
    expect(currentWorkflow.value?.started_at).toBe('now')
    expect(showToast).not.toHaveBeenCalled()
  })

  it('reads the list alone when nothing is on screen', async () => {
    await runner().refreshRunner()
    expect(loadActive).toHaveBeenCalledTimes(1)
    expect(getWorkflowStatus).not.toHaveBeenCalled()
  })

  it('says so when the status cannot be read', async () => {
    currentWorkflow.value = wf('a')
    getWorkflowStatus.mockResolvedValue(null)
    await runner().refreshRunner()
    expect(showToast.mock.calls).toEqual([['workflow.builder.refreshFailed', 'warning']])
  })
})

describe('handleRestored', () => {
  function withReload(result: unknown) {
    return useRunnerSelection({
      t: (k) => k, showToast, navigateToRunner: vi.fn(), activeWorkflows, currentWorkflow, executingWorkflow,
      startWorkflow, getWorkflowStatus, reload: async () => result,
    })
  }

  it('warns that the lists are stale when the reload resolves false', async () => {
    await withReload(false).handleRestored({ workflowId: 'a' })
    expect(showToast.mock.calls).toEqual([['workflow.builder.restoreListsStale', 'warning']])
  })

  it('stays quiet when the reload succeeds', async () => {
    await withReload(true).handleRestored({ workflowId: 'a' })
    expect(showToast).not.toHaveBeenCalled()
  })
})
