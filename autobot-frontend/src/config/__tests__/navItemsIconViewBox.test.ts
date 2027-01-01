// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// GH#12729: nav icons mix Heroicons' 24-grid and 20-grid sets, whose path
// coordinates differ. App.vue rendered every one in a hardcoded viewBox
// "0 0 20 20", so 24-grid glyphs ran past the box and clipped at the edge
// (nav.home reached y=21.29 in a 20-high box).

import { describe, expect, it } from 'vitest'
import { adminMenuItems, navIconItems, navItems, profileMenuItems } from '../navItems'
import { ICONS } from '@/components/ui/Icon.vue'
import { bounds } from '@/test/utils/svgPath'

// The header icon cluster (#18240) renders the same way, so it is checked too.
const ALL_ITEMS = [...navItems, ...navIconItems]

function boxOf(item: { iconViewBox?: string }): number {
  const vb = item.iconViewBox ?? '0 0 20 20'
  const parts = vb.split(/\s+/).map(Number)
  return Math.max(parts[2], parts[3])
}

describe('nav icon viewBox (GH#12729)', () => {
  it('no icon path escapes the viewBox it is rendered in', () => {
    const offenders: string[] = []
    for (const item of ALL_ITEMS) {
      const paths = item.iconPaths ?? (item.icon ? [item.icon] : [])
      const box = boxOf(item)
      for (const d of paths) {
        const { minX, minY, maxX, maxY } = bounds(d)
        if (maxX > box + 0.05 || maxY > box + 0.05 || minX < -0.05 || minY < -0.05) {
          offenders.push(`${item.labelKey}: (${minX}, ${minY})-(${maxX}, ${maxY}) outside ${box}`)
        }
      }
    }
    expect(offenders).toEqual([])
  })

  it('24-grid paths are tagged so they are not rendered in a 20 box', () => {
    for (const item of ALL_ITEMS) {
      const paths = item.iconPaths ?? (item.icon ? [item.icon] : [])
      const extent = Math.max(0, ...paths.map((d) => Math.max(bounds(d).maxX, bounds(d).maxY)))
      if (extent > 20.05) {
        expect(item.iconViewBox, `${item.labelKey} is a 24-grid path`).toBe('0 0 24 24')
      }
    }
  })

  it('Preferences draws the one settings cog, on its 24 grid (#18240)', () => {
    const prefs = navIconItems.find((item) => item.to === '/preferences')
    expect(prefs?.iconPaths).toEqual([ICONS.cog])
    expect(prefs?.iconViewBox).toBe('0 0 24 24')
    expect(prefs?.iconStroke).toBe(true)
  })

  it('Home draws the one canonical house glyph, stroked on its 24 grid', () => {
    const home = navItems.find((item) => item.to === '/home')
    expect(home?.iconPaths).toEqual([ICONS.home])
    expect(home?.iconViewBox).toBe('0 0 24 24')
    expect(home?.iconStroke).toBe(true)
  })
})

// #12729: an outline drawing shown without `iconStroke` is filled, and comes out
// as a solid blot. A drawing made to be filled closes every one of its subpaths.
// An outline whose subpaths are all closed (four squares) looks the same to this
// check as a solid drawing, so it is not caught.
const MENU_ITEMS = [...ALL_ITEMS, ...profileMenuItems, ...adminMenuItems]

const closesEverySubpath = (d: string) => d.split(/(?=[Mm])/).every((subpath) => /[Zz]\s*$/.test(subpath))

describe('nav icon fill (#12729)', () => {
  it('tells an outline drawing from a solid one', () => {
    expect(closesEverySubpath('M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z')).toBe(false)
    expect(closesEverySubpath('M2 10a8 8 0 018-8v8h8a8 8 0 11-16 0z')).toBe(true)
  })

  it('fills only drawings that close every subpath', () => {
    const filledOutlines = MENU_ITEMS.filter((item) => !item.iconStroke)
      .filter((item) => !(item.iconPaths ?? (item.icon ? [item.icon] : [])).every(closesEverySubpath))
      .map((item) => item.labelKey)
    expect(filledOutlines).toEqual([])
  })
})
