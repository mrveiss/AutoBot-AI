// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The org canvas's tools (#14597, #14844, #14852): the tool nodes, attach and detach, the catalogue
 * behind them, the shortfall on process nodes, and which tool's own view is open.
 * Moved out of `OrgChart.vue`. No optimistic update: a write is confirmed by reading again.
 */
import { computed, ref, watch, type Ref } from 'vue'
import { useLatestRequest } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import type { CanvasNode } from '@/components/workflow/canvasNode'
import type { ProcessNodeSource } from './orgCanvasGraph'
import { markProcessNodes, toolNameFromNode, type ToolNodeSource } from './orgCanvasTools'
import { useToolCatalogue } from './useToolCatalogue'
import { useToolDetach } from './useToolDetach'
import { useToolShortfall } from './useToolShortfall'

const logger = createLogger('useOrgCanvasTools')

export interface OrgCanvasToolsDeps {
  companyId: () => string
  resolveCompanyId: () => Promise<string>
  processNodes: Ref<ProcessNodeSource[]>
  /** The server's reason, or the translated fallback for `key`. */
  describe: (err: unknown, key: string) => string
}

function isToolRow(row: ToolNodeSource): row is ToolNodeSource {
  return typeof row?.role_id === 'string' && typeof row?.role_name === 'string' && typeof row?.tool_name === 'string'
}

/** The tool nodes: "failed" is kept apart from "none" (#14064, #13617, #14556). */
function useToolNodes(deps: OrgCanvasToolsDeps) {
  const api = useApiClient()
  const toolNodes = ref<ToolNodeSource[]>([])
  const toolNodesLoaded = ref(false)
  const toolNodesFailed = ref(false)
  const toolNodesAttempted = ref(false)
  const latest = useLatestRequest()

  async function read(): Promise<void> {
    const mine = latest.begin()
    try {
      const cid = await deps.resolveCompanyId()
      if (!cid) {
        toolNodes.value = []
        return
      }
      const resp = await api.get<{ nodes: ToolNodeSource[] }>(`/api/llc/companies/${cid}/tool-nodes`)
      if (!latest.isCurrent(mine)) return
      toolNodes.value = (Array.isArray(resp?.nodes) ? resp.nodes : []).filter(isToolRow)
      toolNodesFailed.value = false
      toolNodesLoaded.value = true
    } catch (err: unknown) {
      logger.error('Failed to fetch tool nodes:', err instanceof Error ? err.message : String(err))
      if (!latest.isCurrent(mine)) return
      toolNodes.value = []
      toolNodesFailed.value = true
    } finally {
      if (latest.isCurrent(mine)) toolNodesAttempted.value = true
    }
  }

  /** Read again, past the once-per-visit guard: after a write, or on Retry. */
  async function reload(): Promise<void> {
    toolNodesLoaded.value = false
    await read()
  }

  return { toolNodes, toolNodesLoaded, toolNodesFailed, toolNodesAttempted, read, reload }
}

/** Attach and detach, with one in-flight flag and the error either leaves. */
function useToolWrites(deps: OrgCanvasToolsDeps, written: () => Promise<void>) {
  const api = useApiClient()
  const attachToolRoleId = ref('')
  const attachToolName = ref('')
  const toolMutationInFlight = ref(false)
  const toolMutationError = ref<string | null>(null)

  async function run(write: () => Promise<unknown>, failKey: string): Promise<void> {
    if (toolMutationInFlight.value) return
    toolMutationInFlight.value = true
    toolMutationError.value = null
    try {
      await write()
      await written()
    } catch (err: unknown) {
      logger.error('Tool write failed', err)
      toolMutationError.value = deps.describe(err, failKey)
    } finally {
      toolMutationInFlight.value = false
    }
  }

  async function onToolAttach(): Promise<void> {
    const cid = deps.companyId()
    const roleId = attachToolRoleId.value
    const toolName = attachToolName.value.trim()
    if (!cid || !roleId || !toolName) return
    await run(async () => {
      await api.post(`/api/llc/roles/${cid}/${roleId}/tools`, { tool_name: toolName })
      attachToolName.value = ''
    }, 'llc.orgChart.toolAttachError')
  }

  async function remove(roleId: string, toolName: string): Promise<void> {
    const cid = deps.companyId()
    if (!cid) return
    await run(
      () => api.delete(`/api/llc/roles/${cid}/${roleId}/tools/${encodeURIComponent(toolName)}`),
      'llc.orgChart.toolDetachError',
    )
  }

  return { attachToolRoleId, attachToolName, toolMutationInFlight, toolMutationError, onToolAttach, remove }
}

export function useOrgCanvasTools(deps: OrgCanvasToolsDeps) {
  const nodes = useToolNodes(deps)
  const catalogue = useToolCatalogue(deps.companyId)
  const shortfall = useToolShortfall(deps.companyId)
  const openTool = ref('')

  const written = async (): Promise<void> => {
    void shortfall.load()
    await nodes.reload()
  }
  const writes = useToolWrites(deps, written)
  const detach = useToolDetach(deps.companyId, writes.remove, () =>
    document.querySelector<HTMLElement>('.workflow-canvas-container')?.focus(),
  )

  async function fetchToolNodes(): Promise<void> {
    if (nodes.toolNodesLoaded.value) return
    await nodes.read()
    if (deps.companyId()) void catalogue.load()
  }

  // The process nodes name the (role, workflow) pairs the marker is about.
  watch(deps.processNodes, () => {
    if (deps.companyId()) void shortfall.load()
  })

  const catalogueByName = computed(() => new Map((catalogue.entries.value ?? []).map((e) => [e.name, e])))
  const markShortfall = (list: CanvasNode[]): CanvasNode[] =>
    markProcessNodes(list, shortfall.rows.value, Boolean(shortfall.error.value))

  /** A tool node opens the tool's own view. False when the id names no tool. */
  function openToolNode(nodeId: string): boolean {
    const name = toolNameFromNode(nodeId)
    if (name) openTool.value = name
    return name !== null
  }

  return {
    ...nodes,
    ...writes,
    reloadToolNodes: nodes.reload,
    fetchToolNodes,
    detach,
    openTool,
    openToolNode,
    catalogueByName,
    catalogueFailed: computed(() => Boolean(catalogue.error.value)),
    reloadCatalogue: catalogue.load,
    shortfallFailed: computed(() => Boolean(shortfall.error.value)),
    reloadShortfall: shortfall.load,
    markShortfall,
  }
}
