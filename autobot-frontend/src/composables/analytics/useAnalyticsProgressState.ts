// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * What the analytics progress line reports (#23115): the page's own panel loads, never the indexing run.
 */
import { ref, watch, type Ref } from 'vue'

export type AnalyticsProgressState = 'idle' | 'panelsLoaded' | 'panelsPartial' | 'panelsFailed'

type Translate = (key: string, params?: Record<string, unknown>) => string

interface PanelCounts {
  failedCount: Ref<number>
  completedCount: Ref<number>
  totalCount: Ref<number>
}

export function useAnalyticsProgressState(progressStatus: Ref<string>, t: Translate) {
  const progressState = ref<AnalyticsProgressState>('idle')
  // Any other status text resets the state (sync, so the reporters below can set it right after their text).
  watch(progressStatus, () => { progressState.value = 'idle' }, { flush: 'sync' })

  const report = (text: string, state: AnalyticsProgressState) => {
    progressStatus.value = text
    progressState.value = state
  }

  function reportPanelLoads(runner: PanelCounts): void {
    const failed = runner.failedCount.value
    const total = runner.totalCount.value
    if (failed > 0) {
      report(t('analytics.codebase.status.loadPartialFailed', { failed, total }), 'panelsPartial')
      return
    }
    const loaded = runner.completedCount.value
    report(t('analytics.codebase.status.panelsLoaded', { loaded, total }), 'panelsLoaded')
  }

  function reportPanelLoadFailed(error: string): void {
    report(t('analytics.codebase.status.loadFailed', { error }), 'panelsFailed')
  }

  return { progressState, reportPanelLoads, reportPanelLoadFailed }
}
