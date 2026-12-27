// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** What a finished upload still has to do must not reach into the next one (#24026). */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { effectScope, type EffectScope } from 'vue'
import { useKnowledgeUploadFeedback } from './useKnowledgeUploadFeedback'

let scope: EffectScope
beforeEach(() => {
  vi.useFakeTimers()
  scope = effectScope()
})
afterEach(() => {
  scope.stop()
  vi.useRealTimers()
})

it('finishes the last upload before the next one begins, and not in the middle of it', () => {
  const feedback = scope.run(useKnowledgeUploadFeedback)!
  const after = vi.fn(() => feedback.hideProgress())
  feedback.showNotice('in part', after)
  feedback.begin()
  expect(after).toHaveBeenCalledTimes(1)
  expect(feedback.noticeMessage.value).toBe('')

  feedback.startProgress('Uploading', '')
  vi.runAllTimers()
  expect(after).toHaveBeenCalledTimes(1)
  expect(feedback.progress.show).toBe(true)
})

it('clears a success message by itself and leaves a notice standing', () => {
  const feedback = scope.run(useKnowledgeUploadFeedback)!
  feedback.showSuccess('done')
  feedback.showNotice('in part')
  vi.runAllTimers()
  expect([feedback.successMessage.value, feedback.noticeMessage.value]).toEqual(['', 'in part'])
})
