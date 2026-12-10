// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// control_workflow has no reject action, so a denial must never be sent as approve_step (#23002).
import { describe, it, expect, vi } from 'vitest'
import { apiService } from '../api.js'

describe('approveWorkflowStep rejection (#23002)', () => {
  it('throws on approved: false and sends no request', async () => {
    const post = vi.spyOn(apiService, 'post')
    await expect(
      apiService.approveWorkflowStep('workflow-123', {
        workflowId: 'workflow-123',
        stepId: 'step-2',
        approved: false,
        comment: 'not this one'
      })
    ).rejects.toThrow(/not supported/)
    expect(post).not.toHaveBeenCalled()
  })
})
