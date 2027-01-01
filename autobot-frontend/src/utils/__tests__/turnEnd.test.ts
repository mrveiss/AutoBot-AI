// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect } from 'vitest'
import { endsUnfinished, hasEndWords } from '../turnEnd'

describe('endsUnfinished (#13105)', () => {
  it.each(['set it to', 'I want to.', 'open the file and', 'well, um...'])('holds "%s"', (text) => {
    expect(endsUnfinished(text, 'en')).toBe(true)
  })

  it.each(['set it to 250', 'what is it for?', 'stop that!', 'open the file', ''])('lets "%s" go', (text) => {
    expect(endsUnfinished(text, 'en')).toBe(false)
  })

  it('is keyed by language, with no hold for a language without a list', () => {
    expect(endsUnfinished('set it to', 'en-GB')).toBe(true)
    expect(endsUnfinished('set it to', 'lv')).toBe(false)
    expect(endsUnfinished('set it to', '')).toBe(false)
    expect(hasEndWords('lv')).toBe(false)
  })
})
