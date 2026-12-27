// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * What the Knowledge upload screen tells the user (#18244): the overall progress bar, a success
 * message that clears itself, a notice that stays until the next upload and a transient error. The three entry forms share one instance,
 * so only one of them is "submitting" and one banner is shown.
 */
import { ref } from 'vue'
import { useUploadProgress } from '@/composables/useUploadProgress'
import { useTransientError } from '@/composables/useTransientError'

const SUCCESS_MS = 3000
const ERROR_MS = 5000

export function useKnowledgeUploadFeedback() {
  const progress = useUploadProgress()
  const successMessage = ref('')
  const noticeMessage = ref('')
  const isSubmitting = ref(false)
  const { message: errorMessage, show: showError, clear: clearError } = useTransientError(ERROR_MS)

  // What still has to happen once the last result could be read. The next upload doesn't wait for it, and a late
  // one must not touch that upload's own messages and progress bar (#24026).
  let pending: { timer: ReturnType<typeof setTimeout>; run: () => void } | null = null

  function later(run: () => void): void {
    finishPending()
    pending = { run, timer: setTimeout(finishPending, SUCCESS_MS) }
  }

  function finishPending(): void {
    if (!pending) return
    const { timer, run } = pending
    pending = null
    clearTimeout(timer)
    run()
  }

  /** Show a success message, then clear it (and run `after`) once the user has had time to read it. */
  function showSuccess(message: string, after?: () => void): void {
    finishPending()
    successMessage.value = message
    later(() => {
      successMessage.value = ''
      after?.()
    })
  }

  /** Something the person has to act on, e.g. only a part was stored (#24026); `after` runs as for a success. */
  function showNotice(message: string, after?: () => void): void {
    noticeMessage.value = message
    if (after) later(after)
  }

  function begin(): void {
    finishPending()
    isSubmitting.value = true
    clearError()
    successMessage.value = ''
    noticeMessage.value = ''
  }

  const end = () => { isSubmitting.value = false }

  return { ...progress, successMessage, noticeMessage, isSubmitting, errorMessage, showError, clearError, showSuccess, showNotice, begin, end }
}

export type UploadFeedback = ReturnType<typeof useKnowledgeUploadFeedback>
