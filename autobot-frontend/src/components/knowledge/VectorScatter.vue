<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  VectorScatter — the points of a collection map, drawn by cytoscape at the coordinates the server
  computed (#17570). Nothing is animated: the layout is preset and the view is fitted at once, so there
  is no motion to reduce. The drawing is for pointer users; the list beside it offers the same choices
  to the keyboard and to screen readers.
-->
<template>
  <div class="relative h-96 w-full rounded-lg border border-autobot-border bg-autobot-bg-secondary">
    <div ref="container" class="h-full w-full" aria-hidden="true"></div>
    <div v-if="loading" class="absolute inset-0 flex items-center justify-center">
      <LoadingSpinner :label="t('knowledge.chromaExplorer.map.drawing')" />
    </div>
    <div v-else-if="error" class="absolute inset-0 flex flex-col items-center justify-center gap-2">
      <p class="text-sm text-autobot-error" role="alert">{{ t('knowledge.chromaExplorer.map.drawFailed') }}</p>
      <BaseButton variant="secondary" size="sm" @click="retry">{{ t('knowledge.chromaExplorer.map.retry') }}</BaseButton>
    </div>
    <p v-if="hovered" class="absolute inset-x-2 bottom-2 truncate text-xs text-autobot-text-secondary">
      {{ hovered }}
    </p>
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type cytoscape from 'cytoscape'
import { BaseButton } from '@autobot/ui'
import LoadingSpinner from '@/components/ui/LoadingSpinner.vue'
import { useCytoscapeLibrary } from '@/composables/charts/useCytoscapeLibrary'
import { getCanvasColor } from '@/composables/useCssVars'

export interface ScatterPoint {
  id: string
  x: number
  y: number
  /** The design token that colours the point, e.g. `--chart-3`. */
  token: string
  preview: string
}

const props = defineProps<{ points: ScatterPoint[]; selectedId: string | null }>()
const emit = defineEmits<{ select: [id: string] }>()
const { t } = useI18n()

/** Width in pixels the server's coordinates are spread over, before the view is fitted. */
const SPREAD = 1000

const container = ref<HTMLElement | null>(null)
const hovered = ref('')
let cy: cytoscape.Core | null = null

function elements(): cytoscape.ElementDefinition[] {
  const reach = Math.max(...props.points.flatMap((p) => [Math.abs(p.x), Math.abs(p.y)]), Number.EPSILON)
  return props.points.map((p) => ({
    data: { id: p.id, color: getCanvasColor(p.token), preview: p.preview || p.id },
    position: { x: (p.x / reach) * SPREAD, y: (p.y / reach) * SPREAD },
  }))
}

function markSelected(): void {
  cy?.nodes().removeClass('selected')
  if (props.selectedId) cy?.getElementById(props.selectedId).addClass('selected')
}

function draw(): void {
  const factory = cytoscapeModule.value
  if (!factory || !container.value) return
  cy?.destroy()
  cy = factory({
    container: container.value,
    elements: elements(),
    layout: { name: 'preset', fit: true, padding: 24, animate: false },
    autoungrabify: true,
    style: [
      { selector: 'node', style: { 'background-color': 'data(color)', width: 18, height: 18 } },
      {
        selector: 'node.selected',
        style: { 'border-width': 6, 'border-color': getCanvasColor('--text-primary'), width: 30, height: 30 },
      },
    ],
  })
  cy.on('tap', 'node', (event) => emit('select', event.target.id()))
  cy.on('mouseover', 'node', (event) => (hovered.value = event.target.data('preview')))
  cy.on('mouseout', 'node', () => (hovered.value = ''))
  markSelected()
}

const { loading, error, cytoscapeModule, ensureReady, retry } = useCytoscapeLibrary(draw)

watch(() => props.points, () => ensureReady())
watch(() => props.selectedId, markSelected)
onMounted(ensureReady)
onBeforeUnmount(() => cy?.destroy())
</script>
