// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #14852: a tool node never loads a picture from another server.

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import CanvasToolFacts from '../CanvasToolFacts.vue'

const logo = (logo_url: string) => mount(CanvasToolFacts, { props: { data: { logo_url, tags: ['web'] } } }).find('img')

describe('CanvasToolFacts logo', () => {
  it('shows a logo from our own origin', () => {
    expect(logo('/logos/search.png').attributes('src')).toBe('/logos/search.png')
  })

  it.each(['https://elsewhere.example/a.png', '//elsewhere.example/a.png', 'data:image/png;base64,AA=='])(
    'loads nothing from %s',
    (address) => {
      expect(logo(address).exists()).toBe(false)
    },
  )
})
