// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What each section of Codebase Analytics exports (#24509, #24514): the one map from a section to the value
 * its panel renders, handed to `useCodebaseExport`.
 */
import { computed, ref, shallowRef, watch, type Ref } from 'vue'
import { useCodebaseExport, type SectionType } from './useCodebaseExport'
import {
  buildCallGraphExport,
  buildImportTreeExport,
  buildPatternExport,
  buildProblemAnalyticsExport,
  type PatternResults,
} from './sectionExportData'
import type { ImpactRun } from './resultExports'
import type { DeclarationPages } from './useDeclarationPages'

type ExportDeps = Omit<Parameters<typeof useCodebaseExport>[0], 'sectionData' | 'sourceName'>

/** The refs the sections render, under the names the page holds them by. */
type SectionSource =
  | 'bugPredictionAnalysis' | 'smellsExport' | 'problemsReport' | 'duplicateAnalysis'
  | 'apiEndpointAnalysis' | 'crossLanguageAnalysis' | 'configDuplicatesAnalysis' | 'intelligenceScoresExport'
  | 'codeFindingsExport' | 'dependencyData' | 'environmentAnalysis' | 'codebaseStats' | 'ownershipAnalysis'
  | 'hardcodeAnalysis' | 'systemOverview' | 'communicationPatterns' | 'codeQuality' | 'performanceMetrics'
  | 'chartData' | 'unifiedReport' | 'importTreeData' | 'callGraphData' | 'callGraphSummary'
  | 'callGraphOrphaned'

export type SectionExportSources = Record<SectionSource, Ref<unknown>>

type Deps = ExportDeps & SectionExportSources & {
  selectedSource: Ref<{ id: string; name: string } | null | undefined>
  /** Read in full when it is exported (#24627). */
  declarationPages: DeclarationPages
}

/**
 * What `build` makes, naming the source that was selected when its rows arrived and not one selected
 * later (#24514).
 */
function sourced<T extends object>(deps: Deps, build: () => T | null) {
  const held = shallowRef<(T & { source_id?: string }) | null>(null)
  const stamp = (data: T | null): void => {
    const id = deps.selectedSource.value?.id
    held.value = data && id ? { ...data, source_id: id } : data
  }
  watch(computed(build), stamp, { immediate: true, flush: 'sync' })
  return held
}

/** The four overview cards, each a file of its own. */
function cardExports(deps: Deps) {
  const card = (rows: Ref<unknown>) => sourced(deps, () => (rows.value as object | null) ?? null)
  return {
    systemOverviewExport: card(deps.systemOverview),
    communicationPatternsExport: card(deps.communicationPatterns),
    codeQualityExport: card(deps.codeQuality),
    performanceMetricsExport: card(deps.performanceMetrics),
  }
}

/** The sections whose file is built from more than the one value they render (#24514). */
function builtExports(deps: Deps, patternResults: Ref<PatternResults | null>) {
  const problemAnalyticsExport = computed(() =>
    buildProblemAnalyticsExport(deps.chartData.value as Parameters<typeof buildProblemAnalyticsExport>[0], deps.unifiedReport.value),
  )
  const importTreeExport = sourced(deps, () =>
    buildImportTreeExport(deps.importTreeData.value as Parameters<typeof buildImportTreeExport>[0]),
  )
  const callGraphExport = sourced(deps, () =>
    buildCallGraphExport(
      deps.callGraphData.value as Parameters<typeof buildCallGraphExport>[0],
      deps.callGraphSummary.value as Parameters<typeof buildCallGraphExport>[1],
      deps.callGraphOrphaned.value as Parameters<typeof buildCallGraphExport>[2],
    ),
  )
  const patternExport = sourced(deps, () => buildPatternExport(patternResults.value))
  return { ...cardExports(deps), problemAnalyticsExport, importTreeExport, callGraphExport, patternExport }
}

function sectionData(
  deps: Deps,
  built: ReturnType<typeof builtExports>,
  impactRun: Ref<ImpactRun | null>,
): Record<SectionType, Ref<unknown>> {
  const {
    bugPredictionAnalysis, smellsExport, problemsReport, duplicateAnalysis,
    apiEndpointAnalysis, crossLanguageAnalysis, configDuplicatesAnalysis, intelligenceScoresExport,
    codeFindingsExport, dependencyData, environmentAnalysis, codebaseStats, ownershipAnalysis,
    hardcodeAnalysis,
  } = deps
  const { problemAnalyticsExport, importTreeExport, callGraphExport, patternExport } = built
  const { systemOverviewExport, communicationPatternsExport, codeQualityExport, performanceMetricsExport } = built
  const declarationPages = shallowRef(deps.declarationPages)
  return {
    'bug-prediction': bugPredictionAnalysis as Ref<unknown>,
    'code-smells': smellsExport as Ref<unknown>,
    'problems': problemsReport as Ref<unknown>,
    'duplicates': duplicateAnalysis as Ref<unknown>,
    'declarations': declarationPages as Ref<unknown>,
    'api-endpoints': apiEndpointAnalysis as Ref<unknown>,
    'cross-language': crossLanguageAnalysis as Ref<unknown>,
    'config-duplicates': configDuplicatesAnalysis as Ref<unknown>,
    'code-intelligence': intelligenceScoresExport as Ref<unknown>,
    'code-findings': codeFindingsExport as Ref<unknown>,
    'dependencies': dependencyData as Ref<unknown>,
    'change-impact': impactRun as Ref<unknown>,
    'environment': environmentAnalysis as Ref<unknown>,
    'statistics': codebaseStats as Ref<unknown>,
    'ownership': ownershipAnalysis as Ref<unknown>,
    'hardcodes': hardcodeAnalysis as Ref<unknown>,
    'system-overview': systemOverviewExport as Ref<unknown>,
    'communication-patterns': communicationPatternsExport as Ref<unknown>,
    'code-quality': codeQualityExport as Ref<unknown>,
    'performance-metrics': performanceMetricsExport as Ref<unknown>,
    'problem-analytics': problemAnalyticsExport as Ref<unknown>,
    'import-tree': importTreeExport as Ref<unknown>,
    'call-graph': callGraphExport as Ref<unknown>,
    'pattern-analysis': patternExport as Ref<unknown>,
  }
}

export function useSectionExports(deps: Deps) {
  const impactRun = ref<ImpactRun | null>(null)
  const patternResults = ref<PatternResults | null>(null)
  const { selectedSource } = deps

  const { exportReport, exportSection } = useCodebaseExport({
    sourceName: (id) => (selectedSource.value?.id === id ? selectedSource.value?.name : undefined),
    sectionData: sectionData(deps, builtExports(deps, patternResults), impactRun),
    exportingReport: deps.exportingReport,
    progressStatus: deps.progressStatus,
    reportStatus: deps.reportStatus,
    withSourceId: deps.withSourceId,
    notify: deps.notify,
    t: deps.t,
  })

  // `@export` hands the section as a string; at runtime it is a SectionType.
  const handleExportSection = (section: string, fmt: 'md' | 'json') => exportSection(section as SectionType, fmt)

  return { exportReport, exportSection, handleExportSection, impactRun, patternResults }
}
