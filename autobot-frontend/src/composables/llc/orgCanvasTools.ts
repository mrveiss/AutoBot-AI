// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The tool half of the org canvas (#14597, #14844, #14852): tool nodes, joined to the company's
 * tool catalogue, and the shortfall marker of a process node. Moved out of `orgCanvasGraph.ts`.
 */
import type { CanvasNode } from '@/components/workflow/canvasNode'
import { CANVAS_NODE_WIDTH } from '@/components/workflow/canvasNode'
import type { components } from '@/types/generated/api'
import { COLUMN_GAP, PROCESS_NODE_PREFIX, ROW_HEIGHT, UNGROUPED_COLUMNS } from './orgCanvasGraph'
import type { ProcessNodeSource } from './orgCanvasGraph'

type CatalogueEntry = components['schemas']['ToolCatalogueEntry']
export type ToolShortfallRow = components['schemas']['ToolShortfallRow']

/** A tool a role carries, as returned by ``GET .../tool-nodes`` (#14597). */
export interface ToolNodeSource {
  role_id: string
  role_name: string
  tool_name: string
}

/** Prefix that marks a canvas node as a tool. */
export const TOOL_NODE_PREFIX = 'tool:'

/** One role's identity, as carried inside a tool node's `data.roles`. */
export interface ToolNodeRole {
  role_id: string
  role_name: string
}

/** Role id to name, per tool: one tool used by several roles is one node, not one per role. */
function rolesByTool(tools: ToolNodeSource[]): Map<string, Map<string, string>> {
  const grouped = new Map<string, Map<string, string>>()
  for (const row of tools) {
    let roles = grouped.get(row.tool_name)
    if (!roles) {
      roles = new Map()
      grouped.set(row.tool_name, roles)
    }
    roles.set(row.role_id, row.role_name)
  }
  return grouped
}

/** What the company's catalogue records about one tool; empty when it has no entry. */
function catalogueFacts(entry: CatalogueEntry | undefined): Record<string, unknown> {
  if (!entry) return {}
  return { url: entry.url ?? null, logo_url: entry.logo_url ?? null, tags: entry.tags }
}

/**
 * Lay out tool nodes below the process grid (#14597), one per distinct tool name.
 *
 * An edge connects a tool to every process node whose role is one of the tool's roles. A role is
 * not itself a canvas node, so the roles are carried as data.
 */
export function buildToolCanvasNodes(
  tools: ToolNodeSource[],
  processes: ProcessNodeSource[],
  topOffset: number,
  catalogue: ReadonlyMap<string, CatalogueEntry> = new Map(),
): CanvasNode[] {
  const grouped = rolesByTool(tools)
  return [...grouped.keys()].sort().map((toolName, index) => {
    const roleRefs: ToolNodeRole[] = [...(grouped.get(toolName) ?? [])]
      .map(([role_id, role_name]) => ({ role_id, role_name }))
      .sort((a, b) => a.role_name.localeCompare(b.role_name))
    const roleIds = new Set(roleRefs.map((role) => role.role_id))
    return {
      id: `${TOOL_NODE_PREFIX}${toolName}`,
      type: 'org-tool',
      position: {
        x: (index % UNGROUPED_COLUMNS) * (CANVAS_NODE_WIDTH + COLUMN_GAP),
        y: topOffset + Math.floor(index / UNGROUPED_COLUMNS) * ROW_HEIGHT,
      },
      data: { tool_name: toolName, roles: roleRefs, ...catalogueFacts(catalogue.get(toolName)) },
      connections: processes
        .filter((process) => roleIds.has(process.role_id))
        .map((process) => `${PROCESS_NODE_PREFIX}${process.role_id}:${process.workflow_id}`),
    }
  })
}

/** The tool name behind a tool node's id, or `null` when `nodeId` does not name one. */
export function toolNameFromNode(nodeId: string): string | null {
  if (!nodeId.startsWith(TOOL_NODE_PREFIX)) return null
  const toolName = nodeId.slice(TOOL_NODE_PREFIX.length)
  return toolName.length > 0 ? toolName : null
}

/** What a process node says about its role's tools. Only `ok` is silent. */
export type ProcessToolState = 'ok' | 'missing' | 'not_measured' | 'checking' | 'unchecked'

/**
 * Put each (role, workflow) shortfall on its process node. A read that has not answered, failed, or
 * answered without this pair is never `ok`: an unmeasured workflow must not look equipped.
 */
export function markProcessNodes(
  nodes: CanvasNode[],
  rows: readonly ToolShortfallRow[] | null,
  failed: boolean,
): CanvasNode[] {
  const byPair = new Map((rows ?? []).map((row) => [`${row.role_id}:${row.workflow_id}`, row]))
  const unread: ProcessToolState = failed || rows ? 'unchecked' : 'checking'
  return nodes.map((node) => {
    const data = node.data as Record<string, unknown>
    const row = byPair.get(`${data.role_id}:${data.workflow_id}`)
    const marker = row
      ? { tool_state: row.state, missing_tools: row.missing, tools_measured: row.measured }
      : { tool_state: unread }
    return { ...node, data: { ...data, ...marker } }
  })
}

type Translate = (key: string, params?: Record<string, unknown>) => string

/** The marker's words, for the node and its accessible name; '' when there is nothing to say. */
export function processToolText(data: unknown, t: Translate): string {
  const facts = (data ?? {}) as { tool_state?: ProcessToolState; missing_tools?: string[]; tools_measured?: boolean }
  switch (facts.tool_state) {
    case 'missing': {
      const tools = (facts.missing_tools ?? []).join(', ')
      const key = facts.tools_measured === false ? 'llc.toolScreens.missingMaybeMore' : 'llc.toolScreens.missing'
      return t(key, { tools })
    }
    case 'not_measured':
      return t('llc.toolScreens.notMeasured')
    case 'checking':
      return t('llc.toolScreens.checking')
    case 'unchecked':
      return t('llc.toolScreens.unchecked')
    default:
      return ''
  }
}
