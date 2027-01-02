// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Impact analysis — "what breaks if I change this" (#13506).
 *
 * Wraps `GET /api/analytics/codebase/impact`, which walks the code graph
 * backwards from a node and reports what transitively calls it. The route
 * requires the code source (#21010): `withSourceId` adds it, so a walk never
 * reads another source's graph.
 *
 * The engine (#13471) was built so a truncated walk cannot pass for a complete
 * one — that is the defect #13468 was filed to remove. The response therefore
 * carries `depth_capped` with its un-expanded frontier, the skipped edges with
 * reasons, and both edge counts. This composable keeps all of it: `isPartial`
 * exists so the UI has a single, hard-to-ignore signal, and no confidence score
 * is derived from the counts (#13482 Q2 bound that).
 */

import { computed, ref } from 'vue'

import i18n from '@/i18n'
import type { ImpactRun } from './resultExports'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { sourceIdInUrl } from '@/utils/sourceIdInUrl'

const logger = createLogger('useImpactAnalysis')

export interface ImpactEdge {
  [key: string]: unknown
}

export interface ImpactResponse {
  indexed: boolean
  root_id?: string
  seed_ids?: string[]
  reached?: string[]
  edges?: ImpactEdge[]
  depth_capped?: boolean
  depth_capped_frontier?: string[]
  skipped_edges?: ImpactEdge[]
  resolved_edge_count?: number
  unresolved_edge_count?: number
  max_depth?: number
  depth_reached?: number
  message?: string
}

export interface UseImpactAnalysisOptions {
  /** Appends the selected code source to a URL; the route requires `source_id` (#21010). */
  withSourceId: (url: string) => string
}

/**
 * Node ids are stored namespaced by their source (`<source_id>:<module path>.<name>`, #21010), so a module
 * path typed by the user is qualified with the selected source; an id that already carries it is left alone.
 */
export function qualifyNodeId(sourceId: string, nodeId: string): string {
  const prefix = `${sourceId}:`
  return nodeId.startsWith(prefix) ? nodeId : `${prefix}${nodeId}`
}

export function useImpactAnalysis({ withSourceId }: UseImpactAnalysisOptions) {
  const loading = ref(false)
  const error = ref<string | null>(null)
  const result = ref<ImpactResponse | null>(null)
  /** The answered walk with its node, source and time, for the export (#24509). */
  const lastRun = ref<ImpactRun | null>(null)

  /** True when the graph has never been built — distinct from "node not found". */
  const notIndexed = computed(() => result.value !== null && result.value.indexed === false)

  /**
   * True when the answer is a lower bound rather than the whole picture.
   *
   * Either the walk hit its depth limit, or edges existed that could not be
   * resolved. Both mean "there may be more callers than shown", and the panel
   * must say so — a partial list rendered as complete is worse than no list,
   * because it reads as evidence that nothing else is affected.
   */
  const isPartial = computed(() => {
    const r = result.value
    if (!r || r.indexed === false) return false
    return Boolean(r.depth_capped) || (r.unresolved_edge_count ?? 0) > 0
  })

  const callerCount = computed(() => result.value?.reached?.length ?? 0)

  async function analyze(nodeId: string, maxDepth?: number): Promise<void> {
    const id = nodeId.trim()
    if (!id) {
      error.value = i18n.global.t('analytics.codebase.impact.needsNodeId')
      return
    }

    // The route requires the code source (#21010); the view's scoper holds the selection.
    const sourceId = sourceIdInUrl(withSourceId('/'))
    if (!sourceId) {
      error.value = i18n.global.t('analytics.codebase.impact.needsSource')
      return
    }

    loading.value = true
    error.value = null
    // #24631: a re-run of the same walk keeps its last answer; another node's does not stand in for it.
    if (lastRun.value?.node_id !== id || lastRun.value.source_id !== sourceId) {
      result.value = null
      lastRun.value = null
    }

    try {
      const depth = maxDepth !== undefined ? { max_depth: maxDepth } : {}
      result.value = (await apiClient.call('get', '/api/analytics/codebase/impact', {
        query: { source_id: sourceId, node_id: qualifyNodeId(sourceId, id), ...depth },
      })) as ImpactResponse
      if (result.value?.indexed !== false) {
        lastRun.value = { node_id: id, source_id: sourceId, ran_at: new Date().toISOString(), result: result.value }
      }
      logger.info(
        'Impact walk for %s: %d reached%s',
        id,
        result.value?.reached?.length ?? 0,
        result.value?.depth_capped ? ' (depth-capped)' : '',
      )
    } catch (err) {
      error.value = 'Impact analysis failed. Please try again.'
      logger.error('Impact analysis failed:', err)
    } finally {
      loading.value = false
    }
  }

  function reset(): void {
    result.value = null
    lastRun.value = null
    error.value = null
  }

  return { lastRun, loading, error, result, notIndexed, isPartial, callerCount, analyze, reset }
}
