// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// After an accepted pause, resume or cancel the shown workflow is re-read, and a failed re-read
// still does not offer the same control again (#21142).

import { describe, it, expect, vi, beforeEach } from 'vitest'

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))

vi.mock('@/utils/ApiClient', () => ({ default: http }))
vi.mock('@/composables/useWebSocket', () => ({ useWebSocket: () => ({ connect: vi.fn(), disconnect: vi.fn(), isConnected: { value: false } }) }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: vi.fn() }) }))

import { useWorkflowBuilder } from '../useWorkflowBuilder'

const flow = (id: string, extra: Record<string, unknown> = {}) =>
  ({ workflow_id: id, steps: [], is_paused: false, is_cancelled: false, ...extra })
const getUrls = () => http.get.mock.calls.map((c) => String(c[0]))

/** The list reload answers empty; `status` answers each status read. */
function answerStatus(status: () => Promise<unknown>) {
  http.get.mockImplementation(async (url: string) => (url.includes('workflow_status') ? status() : { workflows: [] }))
}
const failedRead = async () => { throw new Error('status unavailable') }

function builderShowing(id: string, extra: Record<string, unknown> = {}) {
  const builder = useWorkflowBuilder()
  builder.currentWorkflow.value = flow(id, extra) as never
  return builder
}

describe('run controls re-read the shown workflow (#21142)', () => {
  beforeEach(() => {
    http.get.mockReset()
    http.post.mockReset().mockResolvedValue({ success: true })
  })

  it('cancel shows the server status, read before the list reload', async () => {
    answerStatus(async () => ({ workflow: flow('wf-1', { is_cancelled: true, completed_at: '2026-12-01T10:00:00Z' }) }))
    const builder = builderShowing('wf-1')
    await expect(builder.cancelWorkflow('wf-1')).resolves.toBe(true)
    expect(builder.currentWorkflow.value?.completed_at).toBe('2026-12-01T10:00:00Z')
    const urls = getUrls()
    expect(urls[0]).toContain('workflow_status/wf-1')
    expect(urls[1]).toContain('active_workflows')
  })

  it.each([
    ['cancelWorkflow', {}, { is_cancelled: true }],
    ['pauseWorkflow', {}, { is_paused: true }],
    ['resumeWorkflow', { is_paused: true }, { is_paused: false }],
  ] as const)('%s still counts as done when the re-read fails', async (control, shown, expected) => {
    answerStatus(failedRead)
    const builder = builderShowing('wf-1', shown)
    await expect(builder[control]('wf-1')).resolves.toBe(true)
    expect(builder.currentWorkflow.value).toMatchObject(expected)
    expect(http.post).toHaveBeenCalledTimes(1)
  })

  it('a control on another workflow leaves the shown one alone', async () => {
    answerStatus(failedRead)
    const builder = builderShowing('wf-2')
    await builder.cancelWorkflow('wf-1')
    expect(builder.currentWorkflow.value).toMatchObject({ workflow_id: 'wf-2', is_cancelled: false })
  })

  it('a refused control changes nothing and reads nothing', async () => {
    http.post.mockRejectedValue(new Error('refused'))
    const builder = builderShowing('wf-1')
    await expect(builder.cancelWorkflow('wf-1')).resolves.toBe(false)
    expect(builder.currentWorkflow.value).toMatchObject({ is_cancelled: false })
    expect(http.get).not.toHaveBeenCalled()
  })
})
