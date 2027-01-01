// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Issue #24509: every component on the Codebase Analytics page that shows results has an export.
 *
 * The list is read from the page's template, so a new section is examined without being named here.
 */
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')
const page = readFileSync(resolve(SRC, 'components/analytics/CodebaseAnalytics.vue'), 'utf-8')
/** Split at each comment's start: what follows its end is markup, and an unclosed comment hides the rest. */
const template = page
  .slice(page.indexOf('<template>'), page.indexOf('<script setup'))
  .split('<!--')
  .map((part, i) => (i === 0 ? part : part.split('-->').slice(1).join('-->')))
  .join('')

/** Controls, progress, dialogs and the page's frame: they hold no analysis result. */
const NOT_A_RESULT = [
  'AddSourceModal', 'AnalyticsHeaderControls', 'AnalyticsProgressSection', 'BaseButton', 'CodebaseProjectHeader',
  'EmptyState', 'Icon', 'KnowledgeBaseOptIn', 'ShareSourceModal', 'SourceManager',
]
/** Result views whose export is still to be built: #24514. */
const PENDING = ['CodebaseOverviewPanel', 'PatternAnalysis']

/** Every component tag of the template with its attributes (a `>` inside quotes does not end it). */
const tags = [...template.matchAll(/<([A-Z]\w*)\b(?:[^>"]|"[^"]*")*>/g)].map((m) => ({ name: m[1], tag: m[0] }))
const sections = tags.filter(({ name }) => !NOT_A_RESULT.includes(name) && !PENDING.includes(name))

function sourceOf(name: string): string {
  const path = page.match(new RegExp(`import ${name} from '@/([^']+\\.vue)'`))?.[1]
  expect(path, `${name} is not imported by path`).toBeDefined()
  return readFileSync(resolve(SRC, path!), 'utf-8')
}

describe('every result section of Codebase Analytics can be exported (#24509)', () => {
  it('examines the sections of the page', () => {
    expect(sections.length).toBeGreaterThan(0)
    expect(sections.map((s) => s.name)).toEqual(
      expect.arrayContaining(['CodebaseSecurityPanel', 'CodebaseDependenciesPanel', 'CodebaseImpactPanel']),
    )
  })

  it.each(sections)('$name: the page exports it and it offers the buttons', ({ name, tag }) => {
    expect(tag).toMatch(/@export(-section)?="[^"]*(exportSection|handleExportSection)/)
    expect(sourceOf(name)).toMatch(/<SectionExportButtons\b|emit\('export(-section)?'/)
  })

  it.each(PENDING)('%s: is still on the page without an export', (name) => {
    const found = tags.find((t) => t.name === name)
    expect(found, `${name} left the page: remove it from PENDING`).toBeDefined()
    expect(found!.tag, `${name} has an export: remove it from PENDING`).not.toContain('@export')
  })
})
