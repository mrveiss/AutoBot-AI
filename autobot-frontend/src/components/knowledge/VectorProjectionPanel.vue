<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  VectorProjectionPanel — the explorer's map of a collection and the nearest documents of one (#17570).

  The map is drawn only when asked for: it is computed on the server for every request. `focus` opens a
  document's neighbours without a map, which is how a search result is looked into.
-->
<template>
  <section class="flex flex-col gap-3" :aria-label="t('knowledge.chromaExplorer.map.title')">
    <h3 class="text-base font-semibold text-autobot-text-primary">{{ t('knowledge.chromaExplorer.map.title') }}</h3>
    <div class="flex flex-wrap items-center gap-3">
      <BaseSegmented v-model="method" :options="methods" :aria-label="t('knowledge.chromaExplorer.map.method')" />
      <BaseButton size="sm" :loading="mapLoading" data-testid="show-map" @click="loadMap(method)">
        {{ t('knowledge.chromaExplorer.map.show') }}
      </BaseButton>
    </div>
    <p class="text-sm text-autobot-text-secondary">{{ t(`knowledge.chromaExplorer.map.${method}Help`) }}</p>

    <div v-if="mapLoading" data-testid="map-loading">
      <LoadingSpinner :label="t('knowledge.chromaExplorer.map.computing')" />
    </div>
    <BaseAlert v-else-if="mapFailed" variant="error" data-testid="map-failed">
      {{ t('knowledge.chromaExplorer.map.failed') }}
    </BaseAlert>
    <template v-else-if="map">
      <BaseAlert v-if="map.error" variant="warning">{{ map.error }}</BaseAlert>
      <EmptyState v-if="emptyReason" data-testid="map-empty" :description="emptyReason" compact />
      <template v-else>
        <p class="text-sm text-autobot-text-secondary" data-testid="map-sample">
          {{ t('knowledge.chromaExplorer.map.sample', { shown: map.sample_size, total: map.total, cap: map.sample_cap }) }}
        </p>
        <BaseSelectMenu v-model="colourBy" :options="colourOptions" :label="t('knowledge.chromaExplorer.map.colourBy')" />
        <ul v-if="legend.length" class="flex flex-wrap gap-3 text-xs text-autobot-text-secondary">
          <li v-for="entry in legend" :key="entry.token" class="flex items-center gap-1">
            <span class="h-3 w-3 rounded-full" :style="{ background: `var(${entry.token})` }"></span>
            {{ entry.label }}
          </li>
        </ul>
        <div class="grid gap-3 lg:grid-cols-3">
          <VectorScatter class="lg:col-span-2" :points="scatter" :selected-id="selectedId" @select="select" />
          <ul class="h-96 overflow-y-auto" :aria-label="t('knowledge.chromaExplorer.map.documents')">
            <li v-for="point in map.points" :key="point.id">
              <button
                type="button"
                class="w-full truncate rounded px-2 py-1 text-left text-sm text-autobot-text-primary hover:bg-autobot-bg-hover"
                :class="{ 'bg-autobot-bg-tertiary': point.id === selectedId }"
                :aria-pressed="point.id === selectedId"
                data-testid="map-point"
                @click="select(point.id)"
              >
                {{ point.preview || point.id }}
              </button>
            </li>
          </ul>
        </div>
      </template>
    </template>

    <div v-if="selectedId" class="flex flex-col gap-2" aria-live="polite" data-testid="neighbours">
      <h4 class="text-sm font-semibold text-autobot-text-primary">
        {{ t('knowledge.chromaExplorer.map.nearest', { id: selectedId }) }}
      </h4>
      <LoadingSpinner v-if="nearLoading" :label="t('knowledge.chromaExplorer.map.searching')" />
      <BaseAlert v-else-if="nearFailed" variant="error" data-testid="near-failed">
        {{ t('knowledge.chromaExplorer.map.nearFailed') }}
      </BaseAlert>
      <EmptyState v-else-if="!neighbours.length" :description="t('knowledge.chromaExplorer.map.noNeighbours')" compact />
      <template v-else>
        <p class="text-xs text-autobot-text-secondary">{{ t('knowledge.chromaExplorer.map.distanceHelp') }}</p>
        <ol class="flex flex-col gap-1">
          <li v-for="row in neighbours" :key="row.id">
            <button
              type="button"
              class="flex w-full justify-between gap-3 rounded px-2 py-1 text-left text-sm text-autobot-text-primary hover:bg-autobot-bg-hover"
              data-testid="neighbour"
              @click="select(row.id)"
            >
              <span class="truncate">{{ row.preview || row.id }}</span>
              <span class="shrink-0 text-autobot-text-secondary">{{ row.distance.toFixed(4) }}</span>
            </button>
          </li>
        </ol>
      </template>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseSegmented, BaseSelectMenu, EmptyState } from '@autobot/ui'
import LoadingSpinner from '@/components/ui/LoadingSpinner.vue'
import { useVectorProjection, type ProjectionMethod } from '@/composables/knowledge/useVectorProjection'
import VectorScatter from './VectorScatter.vue'

const props = defineProps<{ collection: string; focus?: { id: string } | null }>()
const { t } = useI18n()
const { map, mapLoading, mapFailed, loadMap, selectedId, neighbours, nearLoading, nearFailed, select } =
  useVectorProjection(props.collection)

const method = ref<ProjectionMethod>('pca')
const methods = computed(() => [
  { value: 'pca' as const, label: t('knowledge.chromaExplorer.map.pca') },
  { value: 'tsne' as const, label: t('knowledge.chromaExplorer.map.tsne') },
])

const emptyReason = computed(() => {
  const found = map.value
  if (!found) return ''
  if (found.total === 0) return t('knowledge.chromaExplorer.map.emptyCollection')
  if (found.sample_size < found.min_points) {
    return t('knowledge.chromaExplorer.map.tooFew', { count: found.sample_size, min: found.min_points })
  }
  return ''
})

/** Cytoscape and the legend share these; the last one is kept for every value past the ninth. */
const NAMED_TOKENS = 9
const OTHER_TOKEN = '--chart-10'
const NO_COLOUR = 'none'
const colourBy = ref(NO_COLOUR)

const colourOptions = computed(() => {
  const keys = new Set((map.value?.points ?? []).flatMap((point) => Object.keys(point.metadata)))
  return [
    { value: NO_COLOUR, label: t('knowledge.chromaExplorer.map.noColour') },
    ...[...keys].sort().map((key) => ({ value: key, label: key })),
  ]
})

/** The chosen field's most frequent values, each with its own token. */
const tokens = computed(() => {
  const counts = new Map<string, number>()
  if (colourBy.value !== NO_COLOUR) {
    for (const point of map.value?.points ?? []) {
      const value = String(point.metadata[colourBy.value] ?? '')
      counts.set(value, (counts.get(value) ?? 0) + 1)
    }
  }
  const common = [...counts].sort((a, b) => b[1] - a[1]).slice(0, NAMED_TOKENS)
  return new Map(common.map(([value], index) => [value, `--chart-${index + 1}`]))
})

const legend = computed(() => {
  if (colourBy.value === NO_COLOUR) return []
  const named = [...tokens.value].map(([value, token]) => ({
    token,
    label: value || t('knowledge.chromaExplorer.map.noValue'),
  }))
  const more = (map.value?.points ?? []).some((p) => !tokens.value.has(String(p.metadata[colourBy.value] ?? '')))
  return more ? [...named, { token: OTHER_TOKEN, label: t('knowledge.chromaExplorer.map.other') }] : named
})

const scatter = computed(() =>
  (map.value?.points ?? []).map((point) => ({
    id: point.id,
    x: point.x,
    y: point.y,
    preview: point.preview,
    token:
      colourBy.value === NO_COLOUR
        ? '--chart-1'
        : (tokens.value.get(String(point.metadata[colourBy.value] ?? '')) ?? OTHER_TOKEN),
  }))
)

watch(
  () => props.focus,
  (focus) => {
    if (focus) select(focus.id)
  },
  { immediate: true }
)
</script>
