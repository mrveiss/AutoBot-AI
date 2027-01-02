<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  The selected node's relationships, as a list (#17612). An extracted entity's relationships are read for it,
  and the summaries of the fact it came from can be drilled into.
-->
<template>
  <div v-if="extracted || relations.length" class="relations-section" aria-live="polite">
    <h5><Icon name="link" /> {{ $t('knowledge.graph.relationsSection') }}</h5>
    <p v-if="extracted && own.state.value === 'loading'">{{ $t('knowledge.graph.panel.loadingRelations') }}</p>
    <div v-else-if="extracted && own.state.value === 'failed'" class="relations-unread" role="alert">
      <p>{{ $t('knowledge.graph.panel.relationsUnreadable') }}</p>
      <button type="button" @click="readRelations(false)">{{ $t('knowledge.graph.retry') }}</button>
    </div>
    <p v-else-if="shown.length === 0">{{ $t('knowledge.graph.panel.noRelations') }}</p>
    <ul v-else class="relations-list">
      <li v-for="relation in shown" :key="JSON.stringify([relation.from, relation.to, relation.type])">
        <button type="button" :disabled="!nameOf(otherEnd(relation))" @click="emit('navigate', relation)">
          <span class="relation-type">{{ relation.type }}</span>
          <span class="relation-target">
            <Icon :name="relation.from === entity.id ? 'arrow-right' : 'arrow-left'" />
            {{ nameOf(otherEnd(relation)) || otherEnd(relation) }}
          </span>
        </button>
      </li>
    </ul>
  </div>

  <div v-if="documentId" class="relations-section summaries" aria-live="polite">
    <h5><Icon name="layer-group" /> {{ $t('knowledge.graph.panel.summaries') }}</h5>
    <button v-if="trail.length" type="button" class="summary-back" @click="back">
      {{ $t('knowledge.graph.panel.back') }}
    </button>
    <p v-if="summaryState === 'loading'">{{ $t('knowledge.graph.panel.loadingSummaries') }}</p>
    <div v-else-if="summaryState === 'failed'" class="summaries-unread" role="alert">
      <p>{{ $t('knowledge.graph.panel.summariesUnreadable') }}</p>
      <button type="button" @click="readSummaries(false)">{{ $t('knowledge.graph.retry') }}</button>
    </div>
    <template v-else>
      <p v-if="trail.length && branch.data.value.summary">{{ branch.data.value.summary.content }}</p>
      <p v-if="listed.length === 0">
        {{ trail.length ? $t('knowledge.graph.panel.noChildren') : $t('knowledge.graph.panel.noSummaries') }}
      </p>
      <ul v-else class="relations-list">
        <li v-for="summary in listed" :key="summary.id">
          <button type="button" @click="open(summary.id)">{{ summary.content }}</button>
        </li>
      </ul>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import Icon from '@/components/ui/Icon.vue'
import {
  readDocumentSummaries,
  readRelationships,
  readSummaryBranch,
  type StoredSummary,
  type SummaryBranch,
} from '@/composables/knowledge/extractedGraphSource'
import type { GraphEntity, GraphRelation } from '@/composables/knowledge/useKnowledgeGraphEntities'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('KnowledgeGraphEntityPanel')

const props = defineProps<{
  entity: GraphEntity
  /** Every entity the graph holds, for the names of the other ends. */
  entities: readonly GraphEntity[]
  /** The selected entity's links as the graph holds them. */
  relations: readonly GraphRelation[]
}>()
const emit = defineEmits<{ (e: 'navigate', relation: GraphRelation): void }>()

/** One read and its state; a later read makes an earlier answer stale. A quiet read keeps what is shown. */
function tracked<T>(none: T) {
  const data = shallowRef<T>(none)
  const state = ref<'loading' | 'ready' | 'failed'>('loading')
  let latest = 0
  async function load(read: () => Promise<T>, quiet: boolean): Promise<void> {
    const mine = ++latest
    if (!quiet) {
      data.value = none
      state.value = 'loading'
    }
    try {
      const next = await read()
      if (mine !== latest) return
      data.value = next
      state.value = 'ready'
    } catch (error) {
      if (mine !== latest) return
      logger.warn('A graph detail could not be read', error)
      state.value = 'failed'
    }
  }
  return { data, state, load }
}

const own = tracked<GraphRelation[]>([])
const overview = tracked<StoredSummary[]>([])
const branch = tracked<SummaryBranch>({ summary: null, children: [] })
/** The summaries opened so far, the shown one last. */
const trail = ref<string[]>([])

const extracted = computed(() => props.entity.metadata?.extracted === true)
const documentId = computed(() => (extracted.value ? (props.entity.metadata?.documentId as string) : ''))
const shown = computed(() => (extracted.value ? own.data.value : props.relations))
const summaryState = computed(() => (trail.value.length ? branch.state.value : overview.state.value))
const listed = computed(() => (trail.value.length ? branch.data.value.children : overview.data.value))

function otherEnd(relation: GraphRelation): string {
  return relation.from === props.entity.id ? relation.to : relation.from
}

function nameOf(id: string): string {
  return props.entities.find((one) => one.id === id)?.name ?? ''
}

function readRelations(quiet: boolean): void {
  const id = props.entity.id
  if (extracted.value) void own.load(() => readRelationships(id), quiet)
}

function readSummaries(quiet: boolean): void {
  const opened = trail.value.at(-1)
  const document = documentId.value
  if (opened) void branch.load(() => readSummaryBranch(opened), quiet)
  else if (document) void overview.load(() => readDocumentSummaries(document), quiet)
}

function open(summaryId: string): void {
  trail.value = [...trail.value, summaryId]
  readSummaries(false)
}

function back(): void {
  trail.value = trail.value.slice(0, -1)
  readSummaries(false)
}

// A reloaded graph hands in a new object for the same entity: that is read again without a spinner (#23560).
watch(
  () => props.entity,
  (next, previous) => {
    const same = next.id === previous?.id
    if (!same) trail.value = []
    readRelations(same)
    readSummaries(same)
  },
  { immediate: true },
)
</script>

<style scoped src="./styles/knowledge-graph-relations.css"></style>
