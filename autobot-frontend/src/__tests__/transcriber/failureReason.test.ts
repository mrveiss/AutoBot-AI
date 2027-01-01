// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24187: a recording nothing was recognised in says why, when the reason is known. */
import { describe, expect, it } from 'vitest'
import { failureKey, RECOGNITION_CODES } from '@/composables/transcriber/failureReason'
import en from '@/i18n/locales/en.json'

const stage = 'TranscriptionUnavailableError'

describe('failureKey for a recording nothing was recognised in', () => {
  it.each(RECOGNITION_CODES)('says why for %s, in words the locale has', (code) => {
    const key = failureKey({ failure_stage: stage, failure_reason: `no engine — x: RuntimeError [${code}]` })

    expect(key).toBe(`transcriber.notices.unrecognisedReason.${code}`)
    expect(en.transcriber.notices.unrecognisedReason).toHaveProperty(code)
  })

  it.each(['no code at all', 'mixed [engine_failed]', 'odd [constructor]'])('stays general for "%s"', (reason) => {
    expect(failureKey({ failure_stage: stage, failure_reason: reason })).toBe('transcriber.failure.noProvider')
  })
})
