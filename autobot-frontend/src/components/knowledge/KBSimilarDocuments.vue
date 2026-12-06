<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  KBSimilarDocuments — "Similar documents" under the document shown in KBSearchDocViewer (#18751).
  Asks GET /api/knowledge_base/documents/{id}/similar (KnowledgeRepository.getSimilarDocuments) for the
  selected document and lists title plus Open. Loading, empty and failed are three different states, so
  an outage never reads as "nothing similar". Open emits the hit; the screen decides how to show it.
-->
<template>
  <section
    class="flex flex-col gap-2 border-t border-[var(--line)] px-4 py-3"
    :aria-label="t('knowledge.similar.title')"
  >
    <h5 class="m-0 text-sm font-semibold text-[var(--text)]">{{ t('knowledge.similar.title') }}</h5>

    <div v-if="view === 'loading'" class="flex items-center gap-2 text-sm text-[var(--muted)]" role="status">
      <BaseSpinner size="sm" />
      {{ t('knowledge.similar.loading') }}
    </div>
    <div v-else-if="view === 'error'" class="flex flex-col items-start gap-2">
      <BaseAlert variant="error" :message="t('knowledge.similar.failed')" />
      <BaseButton variant="outline" size="sm" @click="load">{{ t('knowledge.similar.retry') }}</BaseButton>
    </div>
    <p v-else-if="view === 'empty'" class="m-0 text-sm text-[var(--muted)]">{{ t('knowledge.similar.empty') }}</p>
    <ul v-else class="m-0 flex list-none flex-col gap-1 p-0" data-testid="similar-documents">
      <li v-for="(hit, index) in hits" :key="hit.document?.id || `s-${index}`" class="flex items-center gap-2">
        <span class="min-w-0 flex-1 truncate text-sm text-[var(--text)]">{{ titleOf(hit) }}</span>
        <BaseButton variant="ghost" size="sm" @click="emit('open', hit)">{{ t('knowledge.similar.open') }}</BaseButton>
      </li>
    </ul>
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseSpinner } from '@autobot/ui'
import type { KnowledgeRepository } from '@/models/repositories'
import type { SearchResult } from '@/stores/useKnowledgeStore'
import { createLogger } from '@/utils/debugUtils'
import { formatManPageTitle } from '@/utils/formatHelpers'

/** How many similar documents the list asks for. */
const SIMILAR_LIMIT = 5

const props = defineProps<{
  documentId: string
  repository: Pick<KnowledgeRepository, 'getSimilarDocuments'>
}>()
const emit = defineEmits<{ (e: 'open', result: SearchResult): void }>()

const logger = createLogger('KBSimilarDocuments')
const { t } = useI18n()
const view = ref<'loading' | 'ready' | 'empty' | 'error'>('loading')
const hits = ref<SearchResult[]>([])
let latest = 0

const titleOf = (hit: SearchResult) =>
  formatManPageTitle(hit.document?.title, hit.document?.metadata?.factType, t) || t('knowledge.searchPanel.untitled')

/** Only the newest request may write: a slow answer for a document the user left is dropped. */
async function load(): Promise<void> {
  const ticket = ++latest
  view.value = 'loading'
  try {
    const found = await props.repository.getSimilarDocuments(props.documentId, SIMILAR_LIMIT)
    if (ticket !== latest) return
    hits.value = found
    view.value = found.length ? 'ready' : 'empty'
  } catch (err) {
    if (ticket !== latest) return
    logger.error('Failed to load similar documents:', err)
    view.value = 'error'
  }
}

watch(() => props.documentId, load, { immediate: true })
</script>
