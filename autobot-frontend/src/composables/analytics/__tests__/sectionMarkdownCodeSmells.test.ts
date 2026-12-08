// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The code-smells markdown export names the file category the findings were scoped to (#21130),
 * using the panel's own labels, and lists one row per finding.
 */
import { describe, it, expect, beforeAll } from 'vitest'
import i18n from '@/i18n'
import en from '@/i18n/locales/en.json'
import { buildSmellsExport } from '../codeSmellSummary'
import { generateSectionMarkdown } from '../sectionMarkdown'

const smells = [
  { file_path: 'a.py', severity: 'high', smell_type: 'long_function', line_number: 7, description: 'too long' },
  { file_path: 'b.py', severity: 'low', smell_type: 'magic_number', line_number: 3, description: 'magic' },
]

beforeAll(() => {
  i18n.global.setLocaleMessage('en', en as never)
  i18n.global.locale.value = 'en'
})

describe('code smells markdown export (#21130)', () => {
  it('names the category with the panel label and lists one row per finding', () => {
    const md = generateSectionMarkdown('code-smells', buildSmellsExport(smells, 'test'))
    expect(md).toContain('- **Files:** Test files')
    expect(md).toContain('| a.py | high | long_function | 7 | too long |')
    expect(md).toContain('| b.py | low | magic_number | 3 | magic |')
  })

  it('uses the panel label for the default and all categories', () => {
    const codeMd = generateSectionMarkdown('code-smells', buildSmellsExport(smells, 'code'))
    expect(codeMd).toContain('- **Files:** Production code')
    expect(generateSectionMarkdown('code-smells', buildSmellsExport(smells, 'all'))).toContain('- **Files:** All files')
  })

  it('keeps the raw name of a category the panel has no label for', () => {
    expect(generateSectionMarkdown('code-smells', buildSmellsExport(smells, 'backup'))).toContain('- **Files:** backup')
  })

  it('writes the i18n unknown label when the export carries no category', () => {
    const md = generateSectionMarkdown('code-smells', { summary: { total_smells: 0 }, smells: [] } as never)
    expect(md).toContain('- **Files:** ' + en.common.unknown)
  })
})
