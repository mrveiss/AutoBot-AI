// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #22007, #22008: the density numbers have one home (tokens/density.css), everything that follows the
// unit is a multiple of it, and a region with its own density works those multiples out again.
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, it, expect } from 'vitest'
import chipSource from '../BaseChip.vue?raw'
import { px, resolveInRegion, resolveToken, type Density } from './densityResolve'
import type { App } from './tokenResolve'

const tokens = resolve(dirname(fileURLToPath(import.meta.url)), '../../tokens')
const read = (name: string) => readFileSync(`${tokens}/${name}`, 'utf-8').replace(/\/\*[\s\S]*?\*\//g, '')

const APPS: App[] = ['main', 'slm']
const SCALE = ['xs', 'sm', 'md', 'lg', 'xl', '2xl'].map((step) => `--spacing-${step}`)
const SHARED = [...SCALE, '--tbl-row-h', '--tbl-cell-px', '--tbl-cell-py', '--tbl-head-h', '--table-row-height', '--table-cell-py']
const PER_APP = ['--content-padding-x', '--content-padding-y', '--card-padding']

/** Pixels per density, in the order of SHARED; the same in both apps. */
const SIZES: Record<Density, number[]> = {
  comfortable: [4, 8, 16, 24, 32, 48, 44, 16, 10, 36, 44, 10],
  compact: [3, 6, 12, 18, 24, 36, 32, 12, 6, 32, 32, 6],
  spacious: [6, 12, 24, 36, 48, 72, 52, 20, 14, 40, 52, 14],
}
/** Page edges and card padding, in the order of PER_APP. */
const APP_SIZES: Record<App, Record<Density, number[]>> = {
  main: { comfortable: [16, 24, 16], compact: [12, 18, 12], spacious: [24, 36, 24] },
  slm: { comfortable: [24, 24, 20], compact: [18, 18, 15], spacious: [36, 36, 30] },
}
const DENSITIES = Object.keys(SIZES) as Density[]
const CASES = APPS.flatMap((app) => DENSITIES.map((density) => ({ app, density })))

/** selector -> declared name -> value, for the rules of density.css outside its media query. */
function rules(css: string): Map<string, Map<string, string>> {
  const out = new Map<string, Map<string, string>>()
  for (const [, selector, body] of css.replace(/@media[^{]*\{(?:[^{}]*\{[^{}]*\})*\s*\}/g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const names = [...body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()] as const)
    out.set(selector.replace(/\s+/g, ' ').trim(), new Map(names))
  }
  return out
}

const BASE = ':root, [data-layout-density="comfortable"]'
const DERIVED = ':root, [data-layout-density]'
const density = rules(read('density.css'))
const scope = (name: string) => density.get(name === 'comfortable' ? BASE : `[data-layout-density="${name}"]`)

describe('the density file', () => {
  it('has the three scopes and one derived rule, and adds no class names', () => {
    expect([...density.keys()].sort()).toEqual(
      [BASE, DERIVED, '[data-layout-density="compact"]', '[data-layout-density="spacious"]'].sort(),
    )
  })

  it('every scope sets the same names', () => {
    for (const name of ['compact', 'spacious']) {
      expect([...scope(name)!.keys()], name).toEqual([...scope('comfortable')!.keys()])
    }
  })

  it('nothing is both derived from the unit and written as a number', () => {
    const derived = density.get(DERIVED)!
    expect([...derived.keys()].filter((name) => scope('comfortable')!.has(name))).toEqual([])
    for (const [name, value] of derived) {
      expect(value, name).toMatch(/var\(--(?:spacing-unit|tbl-[\w-]+)\)/)
      expect(value, name).not.toMatch(/\d(?:px|rem|em)\b/)
    }
  })

  it('comes with the adapter, so no app can load one without the other', () => {
    expect(read('adapter.css').trim()).toMatch(/^@import '\.\/density\.css';/)
  })

  it('compact tables keep the comfortable metrics under a finger', () => {
    const touch = read('density.css').match(/@media \(pointer: coarse\) \{\s*\[data-layout-density="compact"\] \{([^}]*)\}/)
    const metrics = [...touch![1].matchAll(/(--tbl-[\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2]])
    expect(metrics).toEqual([...scope('comfortable')!].filter(([name]) => name.startsWith('--tbl-')))
  })
})

describe.each(CASES)('$app, $density', ({ app, density: name }) => {
  const names = [...SHARED, ...PER_APP]
  const expected = [...SIZES[name], ...APP_SIZES[app][name]]

  it('the page has the listed sizes', () => {
    expect(names.map((token) => [token, px(resolveToken(token, name, app))])).toEqual(names.map((token, i) => [token, expected[i]]))
  })

  it('a region with this density on a comfortable page has them too', () => {
    expect(names.map((token) => [token, px(resolveInRegion(token, name, app))])).toEqual(names.map((token, i) => [token, expected[i]]))
  })

  it('so do the contract names the kit components read', () => {
    const pairs = [
      ['--aui-card-padding', '--card-padding'],
      ['--aui-table-row-h', '--tbl-row-h'],
      ['--aui-table-cell-px', '--tbl-cell-px'],
      ['--aui-table-cell-py', '--tbl-cell-py'],
      ['--aui-table-head-h', '--tbl-head-h'],
      ['--aui-density-unit', '--spacing-unit'],
    ]
    for (const [contract, token] of pairs) {
      expect(resolveInRegion(contract, name, app), contract).toBe(resolveToken(token, name, app))
    }
  })
})

describe('the chip follows the density unit', () => {
  const MEDIUM = '\\[data-slot="chip"\\]'
  const SMALL = '\\.aui-chip--sm'
  const padding = (rule: string, axis: string) =>
    chipSource.match(new RegExp(`${rule} \\{[^}]*--aui-chip-pad-${axis}: ([^;]+);`))![1]
  const size = (axis: string, name: Density, rule = MEDIUM) =>
    px(padding(rule, axis).replace('var(--aui-density-unit)', resolveToken('--aui-density-unit', name)))

  it('padding is a multiple of it, and comfortable is the 4px by 12px it always had', () => {
    expect([size('y', 'comfortable'), size('x', 'comfortable')]).toEqual([4, 12])
    expect([size('y', 'compact'), size('x', 'compact')]).toEqual([3, 9])
    expect([size('y', 'spacious'), size('x', 'spacious')]).toEqual([6, 18])
  })

  it('so is the padding of a small chip, 2px by 8px in comfortable', () => {
    const small = (name: Density) => [size('y', name, SMALL), size('x', name, SMALL)]
    expect(small('comfortable')).toEqual([2, 8])
    expect(small('compact')).toEqual([1.5, 6])
    expect(small('spacious')).toEqual([3, 12])
  })

  it('has no rule of its own for a density', () => {
    expect(chipSource).not.toContain('data-layout-density')
  })
})
