// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #22746: non-English locale files no longer store values identical to en.json.
 * A pruned key must still render the English text through `fallbackLocale: 'en'`,
 * while a key the locale does translate keeps its own text (contrast case).
 */

import { describe, it, expect, vi } from 'vitest'
import i18n, { loadLocaleMessages } from '@/i18n'
import en from '@/i18n/locales/en.json'
import de from '@/i18n/locales/de.json'

type Tree = Record<string, unknown>

function leaves(tree: Tree, prefix = ''): Array<[string, unknown]> {
  return Object.entries(tree).flatMap(([key, value]) => {
    const path = prefix ? `${prefix}.${key}` : key
    return value !== null && typeof value === 'object' && !Array.isArray(value)
      ? leaves(value as Tree, path)
      : [[path, value] as [string, unknown]]
  })
}

function lookup(tree: Tree, path: string): unknown {
  return path.split('.').reduce<unknown>((node, part) => (node as Tree | undefined)?.[part], tree)
}

describe('pruned locale keys fall back to English (#22746)', () => {
  it('renders the English text for a key de.json no longer carries', async () => {
    await Promise.all([loadLocaleMessages('en'), loadLocaleMessages('de')])
    const pruned = leaves(en as Tree).find(
      ([path, value]) => typeof value === 'string' && lookup(de as Tree, path) === undefined,
    )
    expect(pruned, 'no key was pruned from de.json').toBeDefined()
    const [path, english] = pruned as [string, string]
    expect(i18n.global.t(path, {}, { locale: 'de' })).toBe(english)
  })

  it('falls back without a console warning per pruned key', async () => {
    await Promise.all([loadLocaleMessages('en'), loadLocaleMessages('de')])
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    try {
      const pruned = leaves(en as Tree).find(
        ([path, value]) => typeof value === 'string' && lookup(de as Tree, path) === undefined,
      )
      i18n.global.t((pruned as [string, unknown])[0], {}, { locale: 'de' })
      expect(warn).not.toHaveBeenCalled()
    } finally {
      warn.mockRestore()
    }
  })

  it('keeps a real translation in de.json', async () => {
    await loadLocaleMessages('de')
    const translated = leaves(de as Tree).find(
      ([path, value]) => typeof value === 'string' && lookup(en as Tree, path) !== value,
    )
    expect(translated).toBeDefined()
    const [path, german] = translated as [string, string]
    expect(i18n.global.t(path, {}, { locale: 'de' })).toBe(german)
  })
})
