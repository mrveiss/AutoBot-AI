// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect } from 'vitest'
import { createSpokenMemory, isEcho } from '../echoText'

const SPOKEN = ['You can stop the service from the panel.', 'Then the update starts by itself, which takes a minute.']

describe('isEcho (#22987)', () => {
  it.each([
    'you can stop the service',
    'Then the update starts by itself',
    'the panel then the update starts', // across two sentences
    'can stop the surface from the panel', // one word misheard
  ])('takes "%s" for the reply heard back', (heard) => {
    expect(isEcho(heard, SPOKEN)).toBe(true)
  })

  it.each([
    'stop', // short, though the reply says it
    'stop the service', // still short
    'what happens to my files', // other words
    'no do not update it at all', // some words of the reply, not most
    'the the the the', // one word answers for one
  ])('lets "%s" interrupt', (heard) => {
    expect(isEcho(heard, SPOKEN)).toBe(false)
  })

  // #21364: the sentences go to the server as written, and are said differently
  it('compares with what is heard of markdown, a link, an address and a path', () => {
    const sent = [
      'Read **the** [install guide](https://example.org/docs/setup) first, then https://example.org/a/b open `the panel`.',
      'The file is in /var/lib/app/data today.',
    ]
    expect(isEcho('read the install guide first then open the panel', sent)).toBe(true)
    expect(isEcho('the file is in today', sent)).toBe(true)
  })

  it('remembers nothing after it is cleared', () => {
    const memory = createSpokenMemory()
    memory.note(SPOKEN[0])
    expect(memory.isEcho('you can stop the service')).toBe(true)
    memory.clear()
    expect(memory.isEcho('you can stop the service')).toBe(false)
  })
})
