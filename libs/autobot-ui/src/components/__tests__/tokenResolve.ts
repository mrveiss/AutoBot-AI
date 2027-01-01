// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Test helper (#17564, #14778): resolves a custom property the way the cascade does for <html>
// carrying the given attributes, from the real stylesheets of either app. jsdom does not resolve
// custom properties across files, so a computed-style read would prove nothing.
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const kitTokens = resolve(here, '../../tokens')
const mainCss = resolve(here, '../../../../../autobot-frontend/src/assets/css')
const slmCss = resolve(here, '../../../../../autobot-slm-frontend/src/assets/styles')

export type App = 'main' | 'slm'
/** What the app sets on <html>, e.g. `{ 'data-theme': 'dark' }`. */
export type RootAttributes = Record<string, string>

// adapter.css imports density.css, so its rules come first
const KIT = [`${kitTokens}/contract.css`, `${kitTokens}/density.css`, `${kitTokens}/adapter.css`]
const MAIN_THEMES = ['dark', 'light', 'contrast', 'contrast-dark', 'mono', 'refined-map', 'accents', 'ember', 'preferences']

/** Each app's token stylesheets, in the order the app loads them. */
const STYLESHEETS: Record<App, string[]> = {
  main: [`${mainCss}/design-tokens.css`, ...MAIN_THEMES.map((name) => `${mainCss}/themes/${name}.css`), ...KIT],
  slm: [`${slmCss}/slm-scheme.css`, `${slmCss}/main.css`, ...KIT],
}

/** The admin console's own stylesheet, with its rules for plain elements. */
export const slmMainCss = () => readFileSync(`${slmCss}/main.css`, 'utf-8')

export interface Rule {
  selectors: string[]
  body: string
}

/** The top-level rules; what sits in an at-rule (`@media`, `@supports`, `@theme`) is not read. */
export function topLevelRules(css: string): Rule[] {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, '')
  const rules: Rule[] = []
  let depth = 0
  let start = 0
  let open = 0
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === '{') {
      if (depth === 0) open = i
      depth += 1
    } else if (text[i] === '}') {
      depth -= 1
      if (depth > 0) continue
      const prelude = text.slice(start, open).split(';').pop()!.trim()
      // a comma inside :not(...) does not separate selectors
      if (!prelude.startsWith('@')) rules.push({ selectors: prelude.split(/,(?![^()]*\))/), body: text.slice(open + 1, i) })
      start = i + 1
    }
  }
  return rules
}

/** Whether `[name="value"]` or `[name]` holds for *attributes*. */
function holds(condition: string, attributes: RootAttributes): boolean {
  const [, name, value] = condition.match(/^\[([\w-]+)(?:=["']([\w-]+)["'])?\]$/) ?? []
  if (!name) throw new Error(`cannot read the selector part ${condition}`)
  return value === undefined ? name in attributes : attributes[name] === value
}

type Element = 'html' | 'region'

/**
 * The specificity with which *selector* matches the element carrying *attributes*, or null when it does
 * not. The element is <html>, or a region inside the page, which `:root` and `html` do not match.
 */
function specificity(selector: string, attributes: RootAttributes, element: Element): number | null {
  const compact = selector.replace(/\s+/g, ' ').trim()
  const free = [...compact.matchAll(/:where\(((?:[^()]|\([^()]*\))*)\)/g)].map((m) => m[1])
  const counted = compact.replace(/:where\((?:[^()]|\([^()]*\))*\)/g, '')
  if (!/^(?::root|html|\[[^\]]+\]|:not\([^)]*\))+$/.test(counted)) return null
  if (element === 'region' && /^(?::root|html)/.test(counted)) return null
  const parts = (text: string) => ({
    refused: [...text.matchAll(/:not\(([^)]*)\)/g)].flatMap((m) => m[1].split(',').map((part) => part.trim())),
    required: text.replace(/:not\([^)]*\)/g, '').match(/\[[^\]]+\]/g) ?? [],
  })
  for (const { refused, required } of [counted, ...free].map(parts)) {
    if (refused.some((part) => holds(part, attributes)) || !required.every((part) => holds(part, attributes))) return null
  }
  const own = parts(counted)
  return own.required.length + own.refused.length + (counted.includes(':root') ? 1 : 0)
}

/** Every custom property declared on the element: the most specific rule wins, and the later one of two equals. */
function declarations(app: App, attributes: RootAttributes, element: Element): Map<string, string> {
  const won = new Map<string, { value: string; rank: number }>()
  for (const file of STYLESHEETS[app]) {
    for (const { selectors, body } of topLevelRules(readFileSync(file, 'utf-8'))) {
      const ranks = selectors.map((s) => specificity(s, attributes, element)).filter((rank): rank is number => rank !== null)
      if (!ranks.length) continue
      const rank = Math.max(...ranks)
      for (const [, name, value] of body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
        if (rank >= (won.get(name)?.rank ?? -1)) won.set(name, { value: value.trim(), rank })
      }
    }
  }
  return new Map([...won].map(([name, { value }]) => [name, value]))
}

type Resolve = (name: string) => string

/**
 * Token names resolved against what is declared on one element. A name it does not declare is inherited,
 * and what is inherited is the parent's finished value: it is not worked out again on this element.
 */
function resolverOver(declared: Map<string, string>, inherited?: Resolve): Resolve {
  const isSet = (name: string): boolean => {
    if (declared.has(name) || !inherited) return declared.has(name)
    try {
      inherited(name)
      return true
    } catch {
      return false
    }
  }
  const valueOf = (name: string, depth: number): string => {
    const value = declared.get(name)
    if (value === undefined && inherited) return inherited(name)
    if (value === undefined) throw new Error(`${name} is not declared`)
    if (depth > 20) throw new Error(`var() cycle at ${name}`)
    return expand(value, depth + 1)
  }
  const expand = (value: string, depth: number): string =>
    value.replace(/var\(\s*(--[\w-]+)\s*(?:,((?:[^()]|\([^()]*\))*))?\)/g, (_match, name: string, fallback?: string) =>
      fallback === undefined || isSet(name) ? valueOf(name, depth) : expand(fallback.trim(), depth),
    )
  return (name) => valueOf(name, 0)
}

/** Resolves token names for one app under one set of root attributes; an undeclared one throws. */
export function tokenResolver(app: App, attributes: RootAttributes): Resolve {
  return resolverOver(declarations(app, app === 'slm' ? { 'data-app': 'slm', ...attributes } : attributes, 'html'))
}

/** The same for an element inside a region of the page that carries *region* itself. */
export function regionResolver(app: App, attributes: RootAttributes, region: RootAttributes): Resolve {
  return resolverOver(declarations(app, region, 'region'), tokenResolver(app, attributes))
}

/** Every theme each app can be in. */
export const APP_THEMES: { app: App; theme: string; attributes: RootAttributes }[] = [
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
export function neededTokens(source: string): string[] {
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
export function contrast(a: string, b: string): number {
  const luminance = (colour: string) => {
    const [r, g, blue] = channels(colour).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * blue
  }
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (light + 0.05) / (dark + 0.05)
}
