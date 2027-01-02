// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What the overview cards, pattern analysis, import tree and call graph export (#24514). Each value is
 * built when its rows arrive, so it names the source they arrived for and not one selected later.
 */
import { ref, watch, type Ref } from 'vue'
import { importTreeTotal } from './importTreeTotal'
import type { ImportTreeNode, OrphanedFunction } from './analyticsTypes'
import {
  buildCallGraphExport,
  buildImportTreeExport,
  buildOverviewExport,
  type CallGraphExport,
  type ImportTreeExport,
  type OverviewExport,
  type PatternsExport,
} from './resultExports'

export function usePanelExports(deps: {
  sourceId: () => string | undefined
  systemOverview: Ref<object | null>
  communicationPatterns: Ref<object | null>
  codeQuality: Ref<object | null>
  performanceMetrics: Ref<object | null>
  importTreeData: Ref<ImportTreeNode[] | null | undefined>
  callGraphData: Ref<object>
  callGraphOrphaned: Ref<OrphanedFunction[]>
  callGraphSummary: Ref<Record<string, unknown> | null>
}) {
  const overviewExport = ref<OverviewExport | null>(null)
  const importTreeExport = ref<ImportTreeExport | null>(null)
  const callGraphExport = ref<CallGraphExport | null>(null)
  const patternsExport = ref<PatternsExport | null>(null)

  const cards = [deps.systemOverview, deps.communicationPatterns, deps.codeQuality, deps.performanceMetrics]
  watch(
    cards,
    ([system, communication, quality, performance]) => {
      overviewExport.value = buildOverviewExport({ system, communication, quality, performance }, deps.sourceId())
    },
    { immediate: true },
  )
  watch(
    deps.importTreeData,
    (files) => {
      const found = files ? importTreeTotal(files) : 0
      importTreeExport.value = buildImportTreeExport(files, found, deps.sourceId())
    },
    { immediate: true },
  )
  watch(
    [deps.callGraphData, deps.callGraphOrphaned, deps.callGraphSummary],
    () => {
      callGraphExport.value = buildCallGraphExport(
        deps.callGraphData.value, deps.callGraphOrphaned.value, deps.callGraphSummary.value, deps.sourceId(),
      )
    },
    { immediate: true },
  )

  /** The pattern panel holds its own rows and hands them up. */
  const keepPatterns = (run: PatternsExport | null): void => {
    patternsExport.value = run && { ...run, source_id: deps.sourceId() }
  }

  return { overviewExport, importTreeExport, callGraphExport, patternsExport, keepPatterns }
}
