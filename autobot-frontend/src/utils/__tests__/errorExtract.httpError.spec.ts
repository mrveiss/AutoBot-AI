// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * #23023: an HttpError's `message` is log text (`HTTP 500: Internal Server Error`). What a user reads is its
 * backend `detail`, or the caller's translated fallback: the `httpErrorText` contract, for both helpers.
 */
import { describe, it, expect } from 'vitest'
import { HttpError } from '@autobot/ui'
import { extractApiErrorMessage, extractErrorMessage } from '../errorExtract'

describe.each([
  ['extractApiErrorMessage', extractApiErrorMessage],
  ['extractErrorMessage', extractErrorMessage],
])('%s with an HttpError (#23023)', (_name, extract) => {
  it('shows the fallback, never the HTTP log text, when the body carried no detail', () => {
    expect(extract(new HttpError(500, 'Internal Server Error'), 'Translated fallback')).toBe('Translated fallback')
    expect(extract(new HttpError(503), 'Translated fallback')).toBe('Translated fallback')
  })

  it("shows the backend's detail when the body carried one", () => {
    const refused = HttpError.withDetail(409, 'Conflict', 'A switch is already running')
    expect(extract(refused, 'Translated fallback')).toBe('A switch is already running')
  })

  it('still shows a plain Error its own message', () => {
    expect(extract(new Error('network down'), 'Translated fallback')).toBe('network down')
  })
})
