// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * A table's empty message runs across the whole table (#24222). The shared `.empty-state` is a flex box, and a
 * cell that is a flex box ignores its colspan: the message was squeezed into the first column.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const src = resolve(__dirname, '../..')
const read = (file: string): string => readFileSync(resolve(src, file), 'utf-8')
const files = import.meta.glob('/src/**/*.vue', { query: '?raw', import: 'default', eager: true }) as Record<string, string>
const CELL = /<td\b[^>]*class="[^"]*\bempty-state\b/
const withMessageCell = Object.entries(files).filter(([, text]) => CELL.test(text))

/** The `display` a component's own style gives `.empty-state`. */
function ownDisplay(text: string): string | undefined {
  const rule = /(?:^|\n)\.empty-state(?:,\s*[^{]+)?\s*\{([^}]*)\}/.exec(text)?.[1] ?? ''
  return /display:\s*([\w-]+)/.exec(rule)?.[1]
}

describe('the message cell of an empty table', () => {
  it('has to undo the shared flex box', () => {
    expect(read('assets/css/components.css')).toMatch(/\n\.empty-state \{\s*display: flex;/)
    expect(withMessageCell.length).toBeGreaterThan(0)
  })

  it.each(withMessageCell)('%s: stays a table cell', (_file, text) => {
    expect(ownDisplay(text)).toBe('table-cell')
  })
})
