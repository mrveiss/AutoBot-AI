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

function refusal(reason: unknown): string {
  useWorkflowSocketNotices().showWorkflowNotice({ type: 'step_rejected_by_judge', workflow_id: 'wf-1', reason })
  return String(toast.mock.calls[0][0])
}

describe('judge refusal notices (#24512)', () => {
  beforeEach(() => toast.mockReset())

  it.each([
    ['judge_unavailable', 'judgeUnavailable'],
    ['evaluation_error', 'judgeEvaluationError'],
  ] as const)('%s has its own sentence', (code, key) => {
    expect(refusal(code)).toBe(`workflow.builder.${key}|`)
    expect(en.workflow.builder[key]).toContain('no judgment could be read')
  })

  it.each(['quota_exhausted', 'constructor', 'timeout', ''])('the unknown code "%s" gets the general sentence', (code) => {
    expect(refusal(code)).toBe('workflow.builder.judgeRefusedUnknown|')
  })

  it('a reason that is a sentence is still shown', () => {
    expect(refusal('Workflow evaluation: REJECT; risk is high')).toBe(
      'workflow.builder.stepRejectedByJudge|Workflow evaluation: REJECT; risk is high',
    )
  })
})
