// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** A judge's degradation code reaches the user as a sentence, never as the code (#24512). */
import { describe, it, expect, vi, beforeEach } from 'vitest'

const toast = vi.hoisted(() => vi.fn())

vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: toast }) }))
vi.mock('@/i18n', () => ({
  default: { global: { t: (key: string, p: Record<string, string> = {}) => `${key}|${Object.values(p).join(',')}` } },
}))

import { useWorkflowSocketNotices } from '../useWorkflowSocketNotices'
import en from '@/i18n/locales/en.json'

function refusal(code: string | null, reason = 'Held: the judge raised'): string {
  const frame = { type: 'step_rejected_by_judge', workflow_id: 'wf-1', reason, reason_code: code }
  useWorkflowSocketNotices().showWorkflowNotice(frame)
  return String(toast.mock.calls[0][0])
}

describe('skipped step notice (#24553)', () => {
  beforeEach(() => toast.mockReset())

  it('is worded from its code and names, not from the server sentence', () => {
    useWorkflowSocketNotices().showWorkflowNotice({
      type: 'step_rejected_by_judge',
      workflow_id: 'wf-1',
      reason: 'step_2 (sum) needs step_1 (fetch), which did not complete',
      reason_code: 'prerequisite_not_completed',
      step_name: 'sum',
      missing_steps: ['fetch', 'check'],
    })
    expect(toast).toHaveBeenCalledWith('workflow.builder.stepPrerequisiteNotCompleted|sum,fetch, check', 'error')
  })
})

describe('judge refusal notices (#24512)', () => {
  beforeEach(() => toast.mockReset())

  it.each([
    ['judge_unavailable', 'judgeUnavailable'],
    ['evaluation_error', 'judgeEvaluationError'],
  ] as const)('%s has its own sentence', (code, key) => {
    expect(refusal(code)).toBe(`workflow.builder.${key}|`)
    expect(en.workflow.builder[key]).toContain('no judgment could be read')
  })

  it.each(['quota_exhausted', 'constructor', 'timed out'])('unknown code "%s" gets the general sentence', (code) => {
    expect(refusal(code)).toBe('workflow.builder.judgeRefusedUnknown|')
  })

  it('a known code that an older server sends as the reason is worded too', () => {
    expect(refusal(null, 'judge_unavailable')).toBe('workflow.builder.judgeUnavailable|')
  })

  it('a refusal with no code and no reason gets the general sentence', () => {
    expect(refusal(null, '')).toBe('workflow.builder.judgeRefusedUnknown|')
  })

  it.each(['Workflow evaluation: REJECT; risk is high', 'Unsafe'])('the uncoded reason "%s" is shown', (reason) => {
    expect(refusal(null, reason)).toBe(`workflow.builder.stepRejectedByJudge|${reason}`)
  })
})
