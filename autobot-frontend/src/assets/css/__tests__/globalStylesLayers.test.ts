// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * A Tailwind class on an element takes effect (#23138).
 *
 * Tailwind's utilities live in a cascade layer, and a rule outside every layer beats every layered
 * one whatever its specificity. An unlayered `* { padding: 0 }` or `p { color: ... }` in a global
 * stylesheet therefore switches off each `p-5` and each `text-autobot-error` on such an element.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'

const assets = resolve(__dirname, '../..')
const read = (rel: string): string => readFileSync(resolve(assets, rel), 'utf-8')

/** Selectors of the rules that stand outside every layer and every media query. */
function unlayered(css: string): string[] {
  const style = document.createElement('style')
  style.textContent = css
  document.head.appendChild(style)
  return Array.from(style.sheet!.cssRules)
    .filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
    .map((rule) => rule.selectorText.replace(/\s+/g, ' ').replace(/"/g, "'"))
}

const SCROLLBAR = ['', '-track', '-thumb', '-thumb:hover'].map((part) => `::-webkit-scrollbar${part}`)

describe('global rules that may beat a Tailwind class', () => {
  afterEach(() => {
    document.head.innerHTML = ''
  })

  it('sees an unlayered rule and not a layered one', () => {
    expect(unlayered('* { margin: 0 } @layer base { p { color: red } } .flex { display: flex }')).toEqual(['*', '.flex'])
  })

  it('base.css keeps only the page frame, the focus marks and the markdown colours outside the layers', () => {
    expect(unlayered(read('base.css'))).toEqual([
      ':root',
      'body',
      '#app',
      ...SCROLLBAR,
      '*', // scrollbar colours only, see below
      '.message-text', // the colours of rendered markdown
      ':focus-visible',
      'a:focus-visible',
      'button:focus-visible',
      "input:where(:not([type='checkbox'], [type='radio'])):focus, textarea:focus, select:focus",
    ])
    expect(read('base.css')).toMatch(/\n\* \{\s*scrollbar-width:[^;]*;\s*scrollbar-color:[^;]*;\s*\}/)
  })

  it('vue-notus.css keeps no utility class outside the layers', () => {
    expect(unlayered(read('vue-notus.css'))).toEqual([
      'body',
      '.fade-slide-enter-active, .fade-slide-leave-active',
      '.fade-slide-enter-from',
      '.fade-slide-leave-to',
      ...SCROLLBAR,
    ])
  })
})

describe('what the classes now show follows the theme', () => {
  it('a border without a colour class takes the line colour of the theme', () => {
    expect(read('tailwind.css')).toContain('border-color: var(--border-default, currentcolor);')
    const borders = read('vue-notus.css').match(/\.border(-[rtb])? \{[^}]*\}/g) ?? []
    expect(borders).toHaveLength(4)
    for (const rule of borders) expect(rule).toContain('var(--border-default)')
  })

  it('rendered markdown takes no colour of the typography plugin', () => {
    const block = /\n\.message-text \{([^}]*)\}/.exec(read('base.css'))?.[1] ?? ''
    const colours = block.match(/--tw-prose-[\w-]+: [^;]+;/g) ?? []
    expect(colours).toHaveLength(17)
    for (const line of colours) expect(line).toMatch(/: var\(--(text|border|bg)-[\w-]+\);$/)
  })

  it('a tick box shows the outline of the theme when it has the focus, not the blue ring of the forms plugin', () => {
    expect(read('tailwind.css')).toMatch(/input\[type='checkbox'\]:focus,\s*input\[type='radio'\]:focus \{\s*box-shadow: none;/)
  })

  it.each(['form-group', 'label', 'modal-body', 'modal-footer'])('%s leaves the spacing around it to the view', (name) => {
    const applied = new RegExp(`@utility ${name} \\{\\s*@apply ([^;]+);`).exec(read('tailwind.css'))?.[1] ?? ''
    expect(applied).not.toBe('')
    expect(applied.split(' ').filter((word) => /^[mp][trblxy]?-/.test(word))).toEqual([])
  })
})
