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
    expect(getWorkflowStatus).toHaveBeenCalledWith('a')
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
    getWorkflowStatus.mockImplementation((id: string) => (id === 'a'
      ? new Promise((r) => { finishA = () => { currentWorkflow.value = slowA; r(slowA) } })
      : Promise.resolve(b)))
    const sel = setup()
    const first = sel.selectWorkflow('a')
    await sel.selectWorkflow('b')
    finishA()
    await first
    expect(currentWorkflow.value?.workflow_id).toBe(b.workflow_id)
  })
})

describe('handleStartWorkflow', () => {
  it('toasts success when the refreshed workflow shows started', async () => {
    startWorkflow.mockImplementation(async () => { currentWorkflow.value = wf('a', 'now'); return 'confirmed' })
    await setup().handleStartWorkflow('a')
    expect(showToast).toHaveBeenCalledWith('workflow.builder.started', 'success')
  })

  it('reports an unconfirmed start when the refresh left the workflow not started', async () => {
    currentWorkflow.value = wf('a')
    startWorkflow.mockResolvedValue('unconfirmed')
    await setup().handleStartWorkflow('a')
    expect(showToast.mock.calls).toEqual([['workflow.builder.startUnconfirmed', 'warning']])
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

/** A promise the test settles by hand. */
function held<T>() {
  let settle: (value: T) => void = () => {}
  const promise = new Promise<T>((r) => { settle = r })
  return { promise, settle }
}

describe('start and refresh edges (#21142)', () => {
  it('blocks a second Start after an accepted one whose status was not read', async () => {
    currentWorkflow.value = wf('a')
    startWorkflow.mockResolvedValue('unconfirmed')
    const sel = setup()
    await sel.handleStartWorkflow('a')
    await sel.handleStartWorkflow('a')
    expect(startWorkflow).toHaveBeenCalledTimes(1)
    expect(sel.acceptedStarts.has('a')).toBe(true)
  })

  it('lets a refused start be tried again', async () => {
    startWorkflow.mockResolvedValue('failed')
    const sel = setup()
    await sel.handleStartWorkflow('a')
    await sel.handleStartWorkflow('a')
    expect(startWorkflow).toHaveBeenCalledTimes(2)
    expect(sel.acceptedStarts.has('a')).toBe(false)
  })

  it('a superseded lookup does not restore the pre-start snapshot of a workflow started since', async () => {
    activeWorkflows.value = [wf('b')]
    const slow = held<ActiveWorkflow | null>()
    getWorkflowStatus.mockImplementation((id: string) => (id === 'a' ? slow.promise : Promise.resolve(wf('b'))))
    startWorkflow.mockImplementation(async () => { currentWorkflow.value = wf('b', 'now'); return 'confirmed' })
    const sel = setup()
    const first = sel.selectWorkflow('a')
    await sel.selectWorkflow('b')
    await sel.handleStartWorkflow('b')
    slow.settle(wf('a'))
    await first
    expect(currentWorkflow.value?.started_at).toBe('now')
  })

  it("takes the toast from the started workflow's own result while another one is selected", async () => {
    currentWorkflow.value = wf('a')
    const answer = held<string>()
    startWorkflow.mockReturnValue(answer.promise)
    const run = setup().handleStartWorkflow('a')
    currentWorkflow.value = wf('b', 'earlier')
    answer.settle('unconfirmed')
    await run
    expect(showToast.mock.calls).toEqual([['workflow.builder.startUnconfirmed', 'warning']])
  })

  it('Refresh reloads the active list and re-reads the selected workflow', async () => {
    currentWorkflow.value = wf('a')
    getWorkflowStatus.mockImplementation(async () => { currentWorkflow.value = wf('a', 'now'); return currentWorkflow.value })
    const reloadActive = vi.fn(async () => true)
    await useRunnerSelection({
      t: (k) => k, showToast, navigateToRunner: vi.fn(), activeWorkflows, currentWorkflow, executingWorkflow,
      startWorkflow, getWorkflowStatus, reloadActive,
    }).handleRefresh()
    expect(reloadActive).toHaveBeenCalled()
    expect(getWorkflowStatus).toHaveBeenCalledWith('a')
    expect(currentWorkflow.value?.started_at).toBe('now')
  })
})

describe('snapshots and superseded reads (#21142)', () => {
  it.each(['before', 'after'] as const)('keeps A started when B answers first, started %s the later selects', async (when) => {
    currentWorkflow.value = wf('a')
    const slowB = held<ActiveWorkflow | null>()
    const slowC = held<ActiveWorkflow | null>()
    // As `readStatus` does: a reply is written while the display is as it was when the read started.
    getWorkflowStatus.mockImplementation(async (id: string) => {
      const reply = await (id === 'b' ? slowB.promise : slowC.promise)
      if (reply) currentWorkflow.value = reply
      return reply
    })
    startWorkflow.mockImplementation(async () => { currentWorkflow.value = wf('a', 'now'); return 'confirmed' })
    const sel = setup()
    const first = sel.selectWorkflow('b')
    if (when === 'before') await sel.handleStartWorkflow('a')
    const second = sel.selectWorkflow('c')
    if (when === 'after') await sel.handleStartWorkflow('a')
    slowB.settle(wf('b'))
    await first
    expect(currentWorkflow.value?.workflow_id).toBe('a')
    expect(currentWorkflow.value?.started_at).toBe('now')
    slowC.settle(null)
    await second
  })

  const refreshing = () => useRunnerSelection({
    t: (k) => k, showToast, navigateToRunner: vi.fn(), activeWorkflows, currentWorkflow, executingWorkflow,
    startWorkflow, getWorkflowStatus,
  })

  it('a superseded status read on Refresh says nothing and keeps the newer snapshot', async () => {
    currentWorkflow.value = wf('a')
    const read = held<ActiveWorkflow | null>()
    getWorkflowStatus.mockReturnValue(read.promise)
    const run = refreshing().handleRefresh()
    currentWorkflow.value = wf('a', 'now') // a newer read landed first
    read.settle(null)
    await run
    expect(showToast).not.toHaveBeenCalled()
    expect(currentWorkflow.value?.started_at).toBe('now')
  })

  it('a failed status read on Refresh is reported as a refresh, not as a failed open', async () => {
    currentWorkflow.value = wf('a')
    getWorkflowStatus.mockResolvedValue(null)
    await refreshing().handleRefresh()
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
