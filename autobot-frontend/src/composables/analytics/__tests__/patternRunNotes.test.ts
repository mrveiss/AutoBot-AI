// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Issue #24636: a pattern analysis says which steps were left out, and why a run ended. */
import { beforeAll, describe, expect, it } from 'vitest'
import { loadLocaleMessages } from '@/i18n'
import { failedRunMessage, skippedStepSentences, type SkippedStep } from '../patternRunNotes'
import { buildPatternExport } from '../sectionExportData'
import { generateSectionMarkdown } from '../sectionMarkdown'

const step = (name: string, reason: string, extra: Partial<SkippedStep> = {}): SkippedStep => ({
  step: name,
  reason_code: reason,
  limit_seconds: null,
  files: null,
  ...extra,
})
const UNKNOWN = 'One step of the analysis was left out.'

// A sentence comes from the app's own instance, which starts with no texts.
beforeAll(() => loadLocaleMessages('en'))

describe('skippedStepSentences', () => {
  it.each([
    [step('batches', 'time_limit', { limit_seconds: 600, files: 1 }), '1 file was not analyzed: the limit of 10 minutes was reached.'],
    [step('clone_detection', 'time_limit', { limit_seconds: 90 }), 'Clone detection was left out: the limit of 90 seconds was reached.'],
    [step('clone_detection', 'no_time_left'), 'Clone detection was left out: no time was left.'],
    [step('clone_detection', 'failed'), 'Clone detection was left out: the step failed.'],
    [step('clone_detection', 'unavailable'), 'Clone detection was left out: the step is not available.'],
    [step('near_miss_detection', 'search_unavailable'), 'The search for near-identical code was left out: the similarity search is not available.'],
    [step('storing_patterns', 'time_limit', { limit_seconds: 60 }), 'does not hold its findings: the limit of 1 minute was reached.'],
    [step('storing_patterns', 'failed'), 'The analysis is complete, but the search for similar patterns does not hold its findings: the step failed.'],
  ])('says what is missing and why: %o', (entry, sentence) => {
    expect(skippedStepSentences([entry])[0]).toContain(sentence)
  })

  it('says a plain sentence for an unknown step or reason, never the key', () => {
    expect(skippedStepSentences([step('new_step', 'failed'), step('clone_detection', 'new_reason')])).toEqual([UNKNOWN, UNKNOWN])
  })

  it('says nothing when the field is absent', () => {
    expect(skippedStepSentences(undefined)).toEqual([])
    expect(skippedStepSentences([])).toEqual([])
  })

  it('makes one sentence of several batches, with the files summed', () => {
    const batches = [10, 5].map((files) => step('batches', 'time_limit', { limit_seconds: 120, files }))

    expect(skippedStepSentences(batches)).toEqual(['15 files were not analyzed: the limit of 2 minutes was reached.'])
  })
})

describe('failedRunMessage', () => {
  const limited = { error: 'raw', error_code: 'analysis_time_limit', error_limit_seconds: 1800 }

  it('names the limit and the step', () => {
    expect(failedRunMessage({ ...limited, error_step: 'scanning_files' }, 'x')).toBe(
      'The analysis stopped after 30 minutes while scanning the files.',
    )
  })

  it('has a general form for an unknown step', () => {
    expect(failedRunMessage({ ...limited, error_step: 'new_step' }, 'x')).toBe('The analysis stopped after 30 minutes.')
  })

  it('keeps the run own text without an error code', () => {
    expect(failedRunMessage({ error: 'Disk full' }, 'Analysis failed')).toBe('Disk full')
    expect(failedRunMessage({}, 'Analysis failed')).toBe('Analysis failed')
  })
})

describe('the pattern export carries the notes', () => {
  const skipped = [step('clone_detection', 'failed')]
  const results = { report: { skipped_steps: skipped }, duplicates: [], regex: [], complexity: [], refactoring: [] }

  it('as the raw list in JSON and as sentences in Markdown', () => {
    const data = buildPatternExport(results)!

    expect(data.skipped_steps).toEqual(skipped)
    const markdown = generateSectionMarkdown('pattern-analysis', data)
    expect(markdown).toContain('> Clone detection was left out: the step failed.')
    expect(markdown).not.toContain('reason_code')
  })

  it('adds nothing when no step was left out', () => {
    expect(buildPatternExport({ ...results, report: {} })).not.toHaveProperty('skipped_steps')
  })
})
