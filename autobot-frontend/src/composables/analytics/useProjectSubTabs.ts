// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { computed } from 'vue'
import type { RouteLocationNormalizedLoaded } from 'vue-router'
import type { IconName } from '@/components/ui/Icon.vue'

/** One tab of an analysed project. `path` is the child route's segment; the overview has none. */
export interface ProjectSubTab {
  path: string
  labelKey: string
  icon: IconName
}

export interface ShownProjectSubTab extends ProjectSubTab {
  active: boolean
}

/** Every child route of `/analytics/codebase/:sourceId` has its tab here, so none is reachable by URL only (#22360). */
export const PROJECT_SUB_TABS: readonly ProjectSubTab[] = [
  { path: '', labelKey: 'analytics.codebase.tabs.overview', icon: 'chart-bar' },
  { path: 'code-quality', labelKey: 'analytics.codebase.tabs.codeQuality', icon: 'check-circle' },
  { path: 'code-review', labelKey: 'analytics.codebase.tabs.codeReview', icon: 'eye' },
  { path: 'evolution', labelKey: 'analytics.codebase.tabs.evolution', icon: 'chart-line' },
  { path: 'technical-debt', labelKey: 'analytics.codebase.tabs.technicalDebt', icon: 'clock' },
  { path: 'code-generation', labelKey: 'analytics.codebase.tabs.codeGeneration', icon: 'bolt' },
]

/** The per-project tabs, and which of them the current route is on (#3436). */
export function useProjectSubTabs(route: RouteLocationNormalizedLoaded) {
  const segment = computed(() => /^\/analytics\/codebase\/[^/]+\/?([^/]*)/.exec(route.path)?.[1])
  const tabs = computed<ShownProjectSubTab[]>(() =>
    PROJECT_SUB_TABS.map((tab) => ({ ...tab, active: tab.path === segment.value })),
  )
  const isOverviewTabActive = computed(() => segment.value === '')
  return { tabs, isOverviewTabActive }
}
