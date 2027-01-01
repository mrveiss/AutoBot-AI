// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #14778, #14779: the kit renders under both apps' token values. Each component's own styles are read for
// the tokens they consume; every one must resolve in every theme of both apps, and what is written in
// one colour on another must be readable there.
import { describe, it, expect } from 'vitest'
import { slmMainCss, tokenResolver, type App, type RootAttributes } from './tokenResolve'

const SOURCES = import.meta.glob<string>('../*.vue', { query: '?raw', import: 'default', eager: true })

const CASES: { app: App; theme: string; attributes: RootAttributes }[] = [
  ...['light', 'dark', 'contrast', 'contrast-dark', 'mono'].map((theme) => ({ app: 'main' as const, theme })),
  ...['light', 'dark', 'contrast', 'mono'].map((theme) => ({ app: 'slm' as const, theme })),
]
  .map((one) => ({ ...one, attributes: { 'data-theme': one.theme } as RootAttributes }))
  .concat(
    ['light', 'dark'].map((theme) => ({
      app: 'main' as const,
      theme: `ember ${theme}`,
      attributes: { 'data-theme': theme, 'data-theme-variant': 'ember' },
    })),
  )

/** Contract tokens *source* needs from the app: read without a fallback and not set by the component itself. */
function neededTokens(source: string): string[] {
  const text = source.replace(/\/\*[\s\S]*?\*\//g, '')
  const own = new Set([...text.matchAll(/['"]?(--aui-[\w-]+)['"]?\s*:/g)].map((m) => m[1]))
  const read = [...text.matchAll(/var\(\s*(--aui-[\w-]+)\s*\)/g)].map((m) => m[1])
  return [...new Set(read)].filter((name) => !own.has(name))
}

function channels(colour: string): number[] {
  const hex = colour.match(/^#([\da-f]{3}|[\da-f]{6})$/i)?.[1]
  if (!hex) throw new Error(`not a plain colour: ${colour}`)
  const full = hex.length === 3 ? [...hex].map((c) => c + c).join('') : hex
  return [0, 2, 4].map((at) => parseInt(full.slice(at, at + 2), 16) / 255)
}

/** WCAG contrast ratio of two hex colours. */
function contrast(a: string, b: string): number {
  const luminance = (colour: string) => {
    const [r, g, blue] = channels(colour).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * blue
  }
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (light + 0.05) / (dark + 0.05)
}

/** Ink, what it is written on. */
const TEXT_PAIRS = [
  ['--aui-color-text', '--aui-color-surface'],
  ['--aui-color-text', '--aui-color-surface-raised'],
  ['--aui-color-text', '--aui-color-surface-sunken'],
  ['--aui-color-text', '--aui-input-bg'],
  ['--aui-color-text-muted', '--aui-color-surface'],
  ['--aui-color-text-muted', '--aui-color-surface-raised'],
  ['--aui-color-text-muted', '--aui-input-bg'],
  ['--aui-color-error-text', '--aui-color-surface'],
  ['--aui-color-error-text', '--aui-color-surface-raised'],
  ['--aui-color-success-text', '--aui-color-surface'],
  ['--aui-color-success-text', '--aui-color-surface-raised'],
  ['--aui-color-warning-text', '--aui-color-surface'],
  ['--aui-color-warning-text', '--aui-color-surface-raised'],
  ['--aui-color-info-text', '--aui-color-surface'],
  ['--aui-color-info-text', '--aui-color-surface-raised'],
  ['--aui-color-primary-contrast', '--aui-color-primary'],
  ['--aui-color-error-contrast', '--aui-color-error-solid'],
  ['--aui-color-text-inverse', '--aui-color-text'],
  ['--aui-table-head-fg', '--aui-table-head-bg'],
]

describe('the kit under the tokens of both apps (#14778, #14779)', () => {
  it('reads the components at all', () => {
    const needed = Object.values(SOURCES).flatMap(neededTokens)
    expect(Object.keys(SOURCES).length).toBeGreaterThan(30)
    expect(new Set(needed).size).toBeGreaterThan(60)
  })

  it('a token no stylesheet declares is reported', () => {
    expect(() => tokenResolver('slm', { 'data-theme': 'light' })('--aui-no-such-token')).toThrow('not declared')
  })

  describe.each(CASES)('$app, $theme', ({ app, attributes }) => {
    const resolve = tokenResolver(app, attributes)

    it('resolves every token each component reads', () => {
      const missing = Object.entries(SOURCES).flatMap(([file, source]) =>
        neededTokens(source).flatMap((name) => {
          try {
            resolve(name)
            return []
          } catch (error) {
            return [`${file}: ${name} (${(error as Error).message})`]
          }
        }),
      )
      expect(missing).toEqual([])
    })

    it.each(TEXT_PAIRS)('%s is readable on %s', (ink, surface) => {
      expect(contrast(resolve(ink), resolve(surface))).toBeGreaterThanOrEqual(4.5)
    })

    it('the edge of an invalid field stands out from the field', () => {
      expect(contrast(resolve('--aui-color-error-border'), resolve('--aui-input-bg'))).toBeGreaterThanOrEqual(3)
    })
  })
})

describe('error words use the readable error colour, not the status fill', () => {
  it.each(Object.entries(SOURCES))('%s', (_file, source) => {
    expect(source).not.toMatch(/[\s;{]color:\s*var\(--aui-color-error\)/)
  })
})

/** *share* of *colour* over *ground*, as `color-mix(in srgb, …)` paints it. */
function tint(colour: string, ground: string, share: number): string {
  const [a, b] = [channels(colour), channels(ground)]
  return `#${a.map((c, i) => Math.round((c * share + b[i] * (1 - share)) * 255).toString(16).padStart(2, '0')).join('')}`
}

describe('the words of an alert and a badge are readable on their own tint (#24016)', () => {
  const STATUSES = ['success', 'warning', 'error', 'info']
  /** The declarations of the rules whose selector ends in *selector*. */
  const rule = (name: string, selector: string): string =>
    [...SOURCES[`../${name}.vue`].matchAll(new RegExp(`\\${selector}\\s*\\{([^}]*)\\}`, 'g'))].map((m) => m[1]).join('')
  /** The share of the status colour in the background of the rule. */
  const share = (name: string, selector: string): number =>
    Number(/background-color:\s*color-mix\(in srgb, var\(--aui-\w+-color\) (\d+)%/.exec(rule(name, selector))?.[1]) / 100

  it.each(STATUSES)('%s takes them from its own readable colour', (status) => {
    // the error rule of the alert is shared with the critical one, which ends its selector
    const alert = status === 'error' ? '.aui-alert--critical' : `.aui-alert--${status}`
    expect(rule('BaseAlert', alert)).toContain(`--aui-alert-text: var(--aui-color-${status}-text);`)
    expect(rule('BaseBadge', `.aui-badge--${status}`)).toContain(`--aui-badge-text: var(--aui-color-${status}-text);`)
  })

  it('names the error alert in the rule that it shares with the critical one', () => {
    expect(SOURCES['../BaseAlert.vue']).toMatch(/\.aui-alert--error,\s*\.aui-alert--critical\s*\{\s*--aui-alert-color:/)
  })

  it('uses them for the words', () => {
    expect(rule('BaseAlert', '.aui-alert')).toContain('\n  color: var(--aui-alert-text);')
    expect(rule('BaseBadge', '.aui-badge--subtle')).toContain('\n  color: var(--aui-badge-text);')
    expect(rule('BaseBadge', '.aui-badge--outline')).toContain('\n  color: var(--aui-badge-text);')
  })

  describe.each(CASES)('$app, $theme', ({ app, attributes }) => {
    const resolve = tokenResolver(app, attributes)
    it.each(STATUSES)('%s', (status) => {
      const [fill, words] = [`--aui-color-${status}`, `--aui-color-${status}-text`].map(resolve)
      for (const part of [share('BaseAlert', '.aui-alert'), share('BaseBadge', '.aui-badge--subtle')]) {
        for (const surface of ['--aui-color-surface', '--aui-color-surface-raised', '--aui-color-surface-sunken']) {
          expect(contrast(words, tint(fill, resolve(surface), part)), `${part} on ${surface}`).toBeGreaterThanOrEqual(4.5)
        }
      }
    })

    it('critical, whose words are mixed with the plain text colour', () => {
      const mixed = /[^-]color: color-mix\(in srgb, var\(--aui-alert-text\) (\d+)%, var\(--aui-color-text\)\)/
      const part = Number(mixed.exec(rule('BaseAlert', '.aui-alert--critical'))?.[1]) / 100
      const words = tint(resolve('--aui-color-error-text'), resolve('--aui-color-text'), part)
      for (const surface of ['--aui-color-surface', '--aui-color-surface-raised', '--aui-color-surface-sunken']) {
        const ground = tint(resolve('--aui-color-error'), resolve(surface), share('BaseAlert', '.aui-alert'))
        expect(contrast(words, ground), surface).toBeGreaterThanOrEqual(4.5)
      }
    })
  })
})

describe("a native list of the kit keeps its arrow under an app's form reset", () => {
  const withSelect = Object.entries(SOURCES).filter(([, source]) => /<select\b/.test(source))

  it('finds the components that have one', () => {
    expect(withSelect.map(([file]) => file.replace(/^(?:\.\.\/)+/, ''))).toEqual(
      expect.arrayContaining(['LanguageSwitcher.vue', 'SchedulePicker.vue', 'ScheduleTimeField.vue']),
    )
  })

  it.each(withSelect)('%s', (_file, source) => {
    expect(source.split('<style')[1]).toMatch(/appearance: auto;/)
  })
})

describe('ember colours a table itself', () => {
  it.each(['light', 'dark'])('%s', (theme) => {
    const builtIn = tokenResolver('main', { 'data-theme': theme })
    const ember = tokenResolver('main', { 'data-theme': theme, 'data-theme-variant': 'ember' })
    const names = ['head-bg', 'head-fg', 'head-border', 'border', 'row-hover', 'row-selected', 'zebra-bg']
    for (const name of names) expect(ember(`--aui-table-${name}`), name).not.toBe(builtIn(`--aui-table-${name}`))
    expect(ember('--aui-table-row-hover')).not.toBe(ember('--aui-color-surface'))
  })
})

describe('the admin console leaves the kit its own colours', () => {
  /** Selectors of a themed rule that end in a bare element the kit also renders. */
  const BARE = /^:root\[data-theme='\w+'\] (?:table )?(?:thead|th|td|input|textarea|select)(?=\s*[,{])/gm
  const paintsKitParts = (css: string) => css.replace(/\/\*[\s\S]*?\*\//g, '').match(BARE) ?? []

  it('a planted rule is found, and one that leaves the kit out is not', () => {
    expect(paintsKitParts(":root[data-theme='dark'] table th,\n:root[data-theme='dark'] input {")).toHaveLength(2)
    expect(paintsKitParts(":root[data-theme='dark'] input:not([data-slot]) {")).toEqual([])
    expect(paintsKitParts(":root[data-theme='dark'] table:not([data-slot]) thead {")).toEqual([])
  })

  it.each(Object.entries(SOURCES))('%s marks its own fields and tables with data-slot', (_file, source) => {
    const template = source.slice(source.indexOf('<template')).split('<style')[0]
    const parts = template.match(/<(?:table|th|td|input|textarea|select)\b(?:"[^"]*"|[^>"])*>/g) ?? []
    expect(parts.filter((part) => !part.includes('data-slot='))).toEqual([])
  })

  it('no themed rule paints a table, a field or a list of the kit', () => {
    expect(paintsKitParts(slmMainCss())).toEqual([])
  })
})
