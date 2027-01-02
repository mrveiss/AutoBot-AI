// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #24014: a value label was written in the colour of its own box, white on white in every light theme.
import { afterEach, describe, expect, it } from 'vitest'
import { chartTheme } from '../chartTheme'

const root = document.documentElement
const paint = (card: string, words: string): void => {
  root.style.setProperty('--bg-secondary', card)
  root.style.setProperty('--text-primary', words)
}

interface Labels {
  style: { colors: string[] }
  background: { enabled: boolean; foreColor: string }
}

afterEach(() => root.removeAttribute('style'))

describe('the options every chart starts from', () => {
  it('write a value label in the text colour, on a box in the colour of the card', () => {
    paint('#ffffff', '#1e2a44')
    const { style, background } = chartTheme('Total').dataLabels as Labels
    expect(background).toMatchObject({ enabled: true, foreColor: '#1e2a44' })
    expect(style.colors).toEqual(['#ffffff'])
  })

  it.each([
    ['#ffffff', 'light'],
    ['#161f31', 'dark'],
  ])('give the menus and tooltips of a chart on %s the %s look', (card, mode) => {
    paint(card, '#808080')
    const options = chartTheme('Total')
    expect(options.theme).toMatchObject({ mode })
    expect(options.tooltip).toMatchObject({ theme: mode })
  })
})
