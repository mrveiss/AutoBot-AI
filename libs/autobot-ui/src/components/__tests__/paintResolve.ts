// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Test helper (#14779): what a mounted element is painted with. The rules of the component's own <style>
// are matched against the real element, and their var()s are worked out from the tokens of an app's
// theme. jsdom loads no component styles and resolves no custom properties across files.

interface StyleRule {
  selector: string
  weight: number
  declarations: [name: string, value: string][]
}

export interface Painter {
  /** The declared properties of *element*, with every token worked out; an undeclared token throws. */
  properties(element: Element): Map<string, string>
  /** The colour text in *element* has, and the colour it stands on. */
  colours(element: Element): { ink: string; ground: string }
}

const VAR = /var\(\s*(--[\w-]+)\s*(?:,((?:[^()]|\([^()]*\))*))?\)/g
/** Hovering and focus come and go; what is read here is the resting state. */
const PASSING_STATE = /:hover|:focus|::/
/** Sizes the headless library measures in a browser and sets on the element. */
const MEASURED = '--reka-'

function styleRules(source: string): StyleRule[] {
  const css = [...source.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)]
    .map((block) => block[1])
    .join('\n')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/@media[^{]*\{(?:[^{}]*\{[^{}]*\})*\s*\}/g, '')
  return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].flatMap(([, selectors, body]) => {
    // `background-color` is read as the shorthand, so that the later of the two wins
    const declarations = [...body.matchAll(/([\w-]+)\s*:\s*([^;]+);/g)].map(
      ([, name, value]): [string, string] => [name === 'background-color' ? 'background' : name, value.trim()],
    )
    return selectors
      .split(/,(?![^()]*\))/)
      .map((selector) => selector.trim())
      .filter((selector) => !PASSING_STATE.test(selector))
      .map((selector) => ({ selector, weight: (selector.match(/[.[]|:(?!not)/g) ?? []).length, declarations }))
  })
}

/** Reads the paint of elements rendered by the component with this *source*, under the tokens of *resolve*. */
export function painter(source: string, resolve: (name: string) => string): Painter {
  const rules = styleRules(source)

  const declared = (element: Element): Map<string, string> => {
    const won = new Map<string, { value: string; weight: number }>()
    for (const { selector, weight, declarations } of rules) {
      if (!element.matches(selector)) continue
      for (const [name, value] of declarations) {
        if (weight >= (won.get(name)?.weight ?? 0)) won.set(name, { value, weight })
      }
    }
    return new Map([...won].map(([name, { value }]) => [name, value]))
  }

  /** The value of *name* on the nearest element from *element* up that declares it and is wanted. */
  const nearest = (element: Element, name: string, wanted: (value: string) => boolean = () => true) => {
    for (let at: Element | null = element; at; at = at.parentElement) {
      const value = declared(at).get(name)
      if (value !== undefined && wanted(value)) return worked(value, at)
    }
    return undefined
  }

  /** The app's value of *name*, or undefined when it declares none. */
  const fromApp = (name: string): string | undefined => {
    try {
      return resolve(name)
    } catch {
      return undefined
    }
  }

  const worked = (value: string, element: Element): string =>
    value.replace(VAR, (_match, name: string, fallback?: string) => {
      const own = nearest(element, name)
      if (own !== undefined) return own
      if (name.startsWith(MEASURED)) return '1px'
      return fallback === undefined ? resolve(name) : (fromApp(name) ?? worked(fallback.trim(), element))
    })

  return {
    properties: (element) => new Map([...declared(element)].map(([name, value]) => [name, worked(value, element)])),
    colours: (element) => ({
      ink: nearest(element, 'color', (value) => value !== 'inherit') ?? resolve('--text-primary'),
      ground: nearest(element, 'background', (value) => value !== 'transparent') ?? resolve('--bg-primary'),
    }),
  }
}
