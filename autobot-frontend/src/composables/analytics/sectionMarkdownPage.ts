// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Markdown of the sections that gained an export in #24514. They share one writer: every field the section
 * holds, a list as one line per row.
 */
import i18n from '@/i18n'
import type { PageExport } from './sectionExportData'
import { skippedStepSentences, type SkippedStep } from './patternRunNotes'

export interface PageSectionDataMap {
  'system-overview': object
  'communication-patterns': object
  'code-quality': object
  'performance-metrics': object
  'problem-analytics': PageExport
  'import-tree': PageExport
  'call-graph': PageExport
  'pattern-analysis': PageExport
}

const isObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)

function inline(value: unknown): string {
  if (Array.isArray(value)) return value.map(inline).join(', ')
  if (isObject(value)) return `{${Object.entries(value).map(([k, v]) => `${k}: ${inline(v)}`).join('; ')}}`
  return String(value ?? i18n.global.t('analytics.codebase.export.notReported')).replace(/\s*\n\s*/g, ' ')
}

function block(key: string, value: unknown, depth: number): string {
  const heading = `\n${'#'.repeat(Math.min(depth, 6))} ${key}\n\n`
  if (Array.isArray(value)) return heading + value.map((row) => `- ${inline(row)}\n`).join('')
  if (isObject(value)) return heading + fields(value, depth + 1)
  return `- **${key}:** ${inline(value)}\n`
}

function fields(data: object, depth: number): string {
  // Plain values first, so that none of them reads as part of the list above it.
  const entries = Object.entries(data).sort(([, a], [, b]) => Number(a instanceof Object) - Number(b instanceof Object))
  return entries.map(([key, value]) => block(key, value, depth)).join('')
}

function generatePageSectionMd(data: object): string {
  const { shortfalls = [], skipped_steps: skipped, ...rest } = data as Partial<PageExport>
  const notes = shortfalls.map((s) => `> ${s.list}: ${i18n.global.t('analytics.codebase.export.held', { held: s.held, found: s.found })}\n`)
  const leftOut = skippedStepSentences(skipped as SkippedStep[] | undefined).map((note) => `> ${note}\n`)
  return [...leftOut, ...notes].join('') + fields(rest, 2)
}

export const pageSectionGenerators: { [S in keyof PageSectionDataMap]: (data: PageSectionDataMap[S]) => string } = {
  'system-overview': generatePageSectionMd,
  'communication-patterns': generatePageSectionMd,
  'code-quality': generatePageSectionMd,
  'performance-metrics': generatePageSectionMd,
  'problem-analytics': generatePageSectionMd,
  'import-tree': generatePageSectionMd,
  'call-graph': generatePageSectionMd,
  'pattern-analysis': generatePageSectionMd,
}
