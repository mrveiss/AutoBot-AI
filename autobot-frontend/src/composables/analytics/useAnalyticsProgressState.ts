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

export function useAnalyticsProgressState(progressStatus: Ref<string>, t: Translate) {
  const progressState = ref<AnalyticsProgressState>('idle')
  // The reset fires on a text change only, so outcome texts must stay distinct from the line before them.
  // Any other status text resets the state (sync, so the reporters below can set it right after their text).
  watch(progressStatus, () => { progressState.value = 'idle' }, { flush: 'sync' })

  /** The one writer of a status line that carries an outcome: text and state are set together. */
  const reportStatus = (text: string, state: AnalyticsProgressState) => {
    progressStatus.value = text
    progressState.value = state
  }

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

  function reportPanelLoadFailed(error: string): void {
    reportStatus(t('analytics.codebase.status.loadFailed', { error }), 'panelsFailed')
  }

  return { progressState, reportStatus, reportPanelLoads, reportPanelLoadFailed }
}
