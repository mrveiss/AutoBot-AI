// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Issue #24631: every section of Codebase Analytics has the one header.
 *
 * The sections are read from the page's template, so a new one is examined without being named here.
 */
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')
const read = (rel: string) => readFileSync(resolve(SRC, rel), 'utf-8')
const page = read('components/analytics/CodebaseAnalytics.vue')

const markup = (source: string) =>
  source.slice(source.indexOf('<template>'), source.lastIndexOf('</template>')).replace(/<!--[\s\S]*?-->/g, '')

/** The page's frame, controls and dialogs: not sections. */
const NOT_A_SECTION = [
  'AddSourceModal', 'AnalyticsHeaderControls', 'AnalyticsProgressSection', 'BaseButton', 'CodebaseProjectHeader',
  'EmptyState', 'Icon', 'KnowledgeBaseOptIn', 'ShareSourceModal', 'SourceManager',
]

const sections = [...new Set([...markup(page).matchAll(/<([A-Z]\w*)\b/g)].map((m) => m[1]))].filter(
  (name) => !NOT_A_SECTION.includes(name),
)

function sourceOf(name: string): string {
  const path = page.match(new RegExp(`import ${name} from '@/([^']+\\.vue)'`))?.[1]
  expect(path, `${name} is not imported by path`).toBeDefined()
  return read(path!)
}

describe('every section of Codebase Analytics has the one header (#24631)', () => {
  it('examines the sections of the page', () => {
    expect(sections).toEqual(expect.arrayContaining(['CodebaseOverviewPanel', 'PatternAnalysis', 'DuplicatesSection']))
  })

  it.each(sections)('%s: uses the header and writes no section heading of its own', (name) => {
    const template = markup(sourceOf(name))
    expect(template).toMatch(/<AnalyticsSectionHeader\b/)
    expect(template).not.toMatch(/<h3\b/)
  })

  it.each([
    ['CodebaseOverviewPanel', 4],
    ['CodebaseDependenciesPanel', 3],
    ['CodebaseChartsSection', 2],
    ['CodebaseIntelligenceScoresPanel', 6],
  ])('%s: has a header for each of its %i sections and cards', (name, headers) => {
    expect(markup(sourceOf(name)).match(/<AnalyticsSectionHeader\b/g)).toHaveLength(headers)
  })
})
