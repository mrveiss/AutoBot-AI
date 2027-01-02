// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** The Cytoscape side of the knowledge graph: its elements, and how an open canvas is changed in place. */

import type { Core, ElementDefinition } from 'cytoscape'
import { ownValue } from '@autobot/ui'
import { getCssVar } from '@/composables/useCssVars'
import type { GraphEntity, GraphRelation } from '@/composables/knowledge/useKnowledgeGraphEntities'

const LABEL_LENGTH = 15
const NEW_NODE_DISTANCE = 120
const GOLDEN_ANGLE = 2.39996
/** Cytoscape refuses to change these on an element it holds. */
const FIXED_KEYS = new Set(['id', 'source', 'target'])

/** The design-token colour of an entity type (#704), read at call time so a theme change is picked up. */
export function getNodeColor(type: string): string {
  const colorMap: Record<string, string> = {
    // Knowledge Base types
    category: getCssVar('--color-primary', '#6366f1'),
    fact: getCssVar('--color-success', '#10b981'),
    // Memory entity types - using chart colors for variety
    conversation: getCssVar('--chart-blue', '#3b82f6'),
    bug_fix: getCssVar('--color-error', '#ef4444'),
    feature: getCssVar('--chart-green', '#22c55e'),
    decision: getCssVar('--color-warning', '#f59e0b'),
    task: getCssVar('--chart-purple', '#8b5cf6'),
    user_preference: getCssVar('--chart-pink', '#ec4899'),
    context: getCssVar('--color-primary', '#6366f1'),
    learning: getCssVar('--chart-teal', '#14b8a6'),
    research: getCssVar('--chart-orange', '#f97316'),
    implementation: getCssVar('--chart-cyan', '#06b6d4'),
    chat_session: getCssVar('--chart-blue', '#3b82f6'),
    // Extracted entity types
    person: getCssVar('--chart-pink', '#ec4899'),
    organization: getCssVar('--chart-orange', '#f97316'),
    concept: getCssVar('--chart-purple', '#8b5cf6'),
    technology: getCssVar('--chart-cyan', '#06b6d4'),
    location: getCssVar('--chart-teal', '#14b8a6'),
    event: getCssVar('--color-warning', '#f59e0b'),
    document: getCssVar('--chart-blue', '#3b82f6')
  }
  return ownValue(colorMap, type, '') || getCssVar('--text-tertiary', '#6b7280')
}

function truncateText(text: string, maxLength: number): string {
  if (text.length <= maxLength) return text
  return text.slice(0, maxLength - 1) + '…'
}

/** The nodes and edges for *entities* and *edges*; `colorOf` gives a type its design-token color. */
export function buildGraphElements(
  entities: readonly GraphEntity[],
  edges: readonly GraphRelation[],
  colorOf: (type: string) => string,
): ElementDefinition[] {
  const nodes: ElementDefinition[] = entities.map((entity) => ({
    data: {
      id: entity.id,
      label: truncateText(entity.name, LABEL_LENGTH),
      color: colorOf(entity.type),
      size: 40 + Math.min((entity.observations?.length || 0) * 3, 20),
      type: entity.type,
    },
  }))
  const links: ElementDefinition[] = edges.map((edge) => ({
    data: {
      id: JSON.stringify([edge.from, edge.to, edge.type]), // unambiguous: `-`-joined ids collide, and two types of one pair are two edges
      source: edge.from,
      target: edge.to,
      label: edge.type,
    },
  }))
  return [...nodes, ...links]
}

/** Beside a node already drawn that the new one links to, else in the middle of what is on screen. */
function placeFor(cy: Core, id: string, edges: ElementDefinition[], index: number): { x: number; y: number } {
  let anchor: { x: number; y: number } | undefined
  for (const { data } of edges) {
    const other = data.source === id ? data.target : data.target === id ? data.source : undefined
    const node = other === undefined ? undefined : cy.getElementById(other as string)
    if (node?.length) {
      anchor = node.position()
      break
    }
  }
  if (!anchor) {
    const view = cy.extent()
    anchor = { x: (view.x1 + view.x2) / 2, y: (view.y1 + view.y2) / 2 }
  }
  const angle = index * GOLDEN_ANGLE
  return { x: anchor.x + NEW_NODE_DISTANCE * Math.cos(angle), y: anchor.y + NEW_NODE_DISTANCE * Math.sin(angle) }
}

/**
 * Make the canvas hold *next* without redrawing it: what stays keeps its position and selection, what is gone is
 * removed, what is new is placed. No layout and no fit runs, so zoom and pan stay.
 */
export function patchGraphElements(cy: Core, next: ElementDefinition[]): void {
  const wanted = new Map(next.map((element) => [element.data.id as string, element]))
  cy.batch(() => {
    cy.elements().forEach((element) => {
      const definition = wanted.get(element.id())
      if (!definition) {
        element.remove()
        return
      }
      element.data(Object.fromEntries(Object.entries(definition.data).filter(([key]) => !FIXED_KEYS.has(key))))
      wanted.delete(element.id())
    })
    const added = [...wanted.values()]
    const edges = next.filter((element) => element.data.source !== undefined)
    // One at a time, so a node linked only to another new one is placed beside it.
    added
      .filter((element) => element.data.source === undefined)
      .forEach((node, index) => cy.add({ ...node, position: placeFor(cy, node.data.id as string, edges, index) }))
    cy.add(added.filter((element) => element.data.source !== undefined))
  })
}
