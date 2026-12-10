// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// control_workflow has no reject action, so a denial must never be sent as approve_step (#23002).
import { describe, it, expect, vi } from 'vitest'

// The default export of @/utils/ApiClient is a Proxy with no own `call`, so it is mocked, not spied on.
const { call } = vi.hoisted(() => ({ call: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { call } }))

import { apiService } from '../api.js'

describe('approveWorkflowStep rejection (#23002)', () => {
  it('throws on approved: false and sends no request', async () => {
    await expect(
      apiService.approveWorkflowStep('workflow-123', {
        workflowId: 'workflow-123',
        stepId: 'step-2',
        approved: false,
        comment: 'not this one'
      })
    ).rejects.toThrow(/not supported/)
    expect(call).not.toHaveBeenCalled()
  })

  it('approves through control_workflow with the step id', async () => {
    call.mockResolvedValue({ success: true })
    await apiService.approveWorkflowStep('workflow-123', {
      workflowId: 'workflow-123',
      stepId: 'step-2',
      approved: true
    })
    expect(call).toHaveBeenCalledWith('post', '/api/workflow-automation/control_workflow', {
      body: { workflow_id: 'workflow-123', action: 'approve_step', step_id: 'step-2' }
    })
  })
})
