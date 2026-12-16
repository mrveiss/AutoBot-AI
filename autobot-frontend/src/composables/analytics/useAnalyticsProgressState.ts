// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * What the analytics progress line reports (#23115): the state of the last outcome, never parsed from its text.
 */
import { ref, watch, type Ref } from 'vue'

export type AnalyticsProgressState =
  | 'idle' | 'panelsLoaded' | 'panelsPartial' | 'panelsFailed'
  | 'indexingCompleted' | 'indexingFailed' | 'indexingCancelled' | 'scansCompleted' | 'scansPartial' | 'exportFailed'

type Translate = (key: string, params?: Record<string, unknown>) => string

interface PanelCounts {
  failedCount: Ref<number>
  completedCount: Ref<number>
  totalCount: Ref<number>
}

type ReportStatus = (text: string, state: AnalyticsProgressState) => void

/** The panel-load and scan-run outcome reporters; each writes text and state through `reportStatus`. */
function createOutcomeReporters(reportStatus: ReportStatus, t: Translate) {
  function reportPanelLoads(runner: PanelCounts): void {
    const failed = runner.failedCount.value
    const total = runner.totalCount.value
    if (failed > 0) {
      reportStatus(t('analytics.codebase.status.loadPartialFailed', { failed, total }), 'panelsPartial')
      return
    }
    const loaded = runner.completedCount.value
    reportStatus(t('analytics.codebase.status.panelsLoaded', { loaded, total }), loaded < total ? 'panelsPartial' : 'panelsLoaded')
  }

  /** Scan-run outcome: success only when every scan completed; a failed or skipped (cancelled) scan is partial. */
  function reportScanRun(runner: PanelCounts): void {
    const succeeded = runner.completedCount.value
    const total = runner.totalCount.value
    const unfinished = runner.failedCount.value > 0 || succeeded < total
    reportStatus(t('analytics.codebase.status.analysisComplete', { succeeded, total }), unfinished ? 'scansPartial' : 'scansCompleted')
  }

  function reportPanelLoadFailed(error: string): void {
    reportStatus(t('analytics.codebase.status.loadFailed', { error }), 'panelsFailed')
  }

  return { reportPanelLoads, reportScanRun, reportPanelLoadFailed }
}

export function useAnalyticsProgressState(progressStatus: Ref<string>, t: Translate) {
  const progressState = ref<AnalyticsProgressState>('idle')
  // The reset fires on a text change only, so outcome texts must stay distinct from the line before them.
  // Any other status text resets the state (sync, so the reporters below can set it right after their text).
  watch(progressStatus, () => { progressState.value = 'idle' }, { flush: 'sync' })

  /** The one writer of a status line that carries an outcome: text and state are set together. */
  const reportStatus: ReportStatus = (text, state) => {
    progressStatus.value = text
    progressState.value = state
  }

  return { progressState, reportStatus, ...createOutcomeReporters(reportStatus, t) }
}
