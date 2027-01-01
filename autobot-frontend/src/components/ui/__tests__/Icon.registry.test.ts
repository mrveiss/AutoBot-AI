// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24419: every drawing of the shared icon registry stays inside its 24x24 view
// box, its stroke included, and two names share a drawing only when they are
// listed as meaning the same.

import { describe, expect, it } from 'vitest'
import { Icon as KitIcon, ICONS as KIT_ICONS } from '@autobot/ui'
import AppIcon, { ICONS } from '@/components/ui/Icon.vue'
import { bounds } from '@/test/utils/svgPath'

const SIZE = 24
// Half of the stroke width of 2 that <Icon> draws with.
const HALF_STROKE = 1

// Names that mean the same thing. A new pair needs a reason to be here.
const SAME_MEANING: string[][] = [
  ['refresh', 'sync', 'sync-alt'],
  ['undo', 'reply'],
  ['play', 'play-circle'],
  ['cog', 'cogs'],
  ['book', 'book-open'],
]

function leavesBox(d: string): boolean {
  const { minX, minY, maxX, maxY } = bounds(d)
  const [low, high] = [HALF_STROKE - 0.01, SIZE - HALF_STROKE + 0.01]
  return minX < low || minY < low || maxX > high || maxY > high
}

describe('the measure itself', () => {
  it('follows an arc past its end points', () => {
    // Both end points are at x=12; the half circle between them reaches x=22.
    expect(bounds('M12 2a10 10 0 010 20').maxX).toBeCloseTo(22, 1)
  })

  it('reads packed arc flags as flags', () => {
    expect(bounds('M10 18a8 8 0 100-16').minY).toBeCloseTo(2, 1)
  })

  it('throws on data that does not advance instead of looping', () => {
    expect(() => bounds('M2 2h4z 5 5')).toThrow('stray data')
  })

  it('counts half of the stroke', () => {
    expect(leavesBox('M0.5 12h10')).toBe(true)
  })

  it('rejects the compress-alt drawing that was cut off', () => {
    expect(
      leavesBox('M9 9V5m0 0H5m4 0L3 3m12 6h4m0 0v-4m0 4l-6-6M9 15v4m0 0H5m4 0l-6 6m12-6h4m0 0v4m0-4l-6 6'),
    ).toBe(true)
  })
})

describe('the main app path of the icon component (#24451)', () => {
  it('is the kit component itself, with the same drawings', () => {
    expect(AppIcon).toBe(KitIcon)
    expect(ICONS).toBe(KIT_ICONS)
  })
})

describe('shared icon registry (#24419)', () => {
  it('keeps every drawing and its stroke inside the 24x24 view box', () => {
    const outside = Object.entries(ICONS).filter(([, d]) => leavesBox(d)).map(([name]) => name)
    expect(outside).toEqual([])
  })

  it('gives two names one drawing only when they are listed as meaning the same', () => {
    const byDrawing = new Map<string, string[]>()
    for (const [name, d] of Object.entries(ICONS)) byDrawing.set(d, [...(byDrawing.get(d) ?? []), name])
    const shared = [...byDrawing.values()].filter((names) => names.length > 1)
    const asKeys = (groups: string[][]) => groups.map((names) => [...names].sort().join(' ')).sort()
    // Equal both ways: a pair that no longer shares a drawing leaves the list too.
    expect(asKeys(shared)).toEqual(asKeys(SAME_MEANING))
  })
})
