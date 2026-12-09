// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { describe, expect, it } from 'vitest'
import { wordTokenList } from '../wordTokens'

describe('wordTokenList (#22797)', () => {
  it('keeps a Cyrillic word whole', () => {
    expect(wordTokenList('Привет, мир!')).toEqual(['привет', 'мир'])
  })

  it('keeps combining marks inside a Devanagari word', () => {
    expect(wordTokenList('हिन्दी भाषा')).toEqual(['हिन्दी', 'भाषा'])
  })

  it('splits ASCII punctuation as before', () => {
    expect(wordTokenList('Hello, world-wide web!')).toEqual(['hello', 'world', 'wide', 'web'])
  })

  it('treats underscore as a separator unless told otherwise', () => {
    expect(wordTokenList('snake_case')).toEqual(['snake', 'case'])
    expect(wordTokenList('snake_case', { splitUnderscore: false })).toEqual(['snake_case'])
  })
})
