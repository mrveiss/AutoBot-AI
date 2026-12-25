// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * A recording's `failure_reason` is server text: it is never shown. The reasons the backend is known to store,
 * by their exact wording, have a locale key; anything else gets the general one.
 */

const KNOWN_REASONS: Record<string, string> = {
  'The knowledge base kept an earlier, nearly identical text, so this version was not added. Remove or edit the earlier entry, then push again.':
    'transcriber.kbPush.similarKept',
  'The transcript is ready, but adding it to the knowledge base failed. Push it again.':
    'transcriber.kbPush.handoverFailed',
  'The run stopped without a result.': 'transcriber.failure.stopped',
}

export function knownReasonKey(reason: string | null | undefined): string | undefined {
  return KNOWN_REASONS[reason ?? '']
}

/** Why a recording's run failed, as a locale key. */
export function failureKey(recording: { failure_stage?: string | null; failure_reason?: string | null }): string {
  if (recording.failure_stage === 'QueueUnavailable') return 'transcriber.rerun.queueUnavailable'
  if (recording.failure_stage === 'Cancelled') return 'transcriber.rerun.cancelled'
  return knownReasonKey(recording.failure_reason) ?? 'transcriber.view.failed'
}
