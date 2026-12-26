<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<!-- Author: mrveiss -->
<!--
  BoardsView (GH#10219) — a company's Kanban and Sprint boards. Each tile opens its board and has a menu
  to rename it; both kinds can be made here (GH#12213, #12695).
  Design: docs/design/mockups/refined-ui/screens/Boards.dc.html
-->
<template>
  <div class="flex flex-col gap-5 p-6">
    <PageHeader class="boards-header" :title="$t('llc.boards.title')" :subtitle="subtitle">
      <template #actions>
        <BaseButton variant="secondary" :title="$t('llc.boards.typeSprintHint')" data-testid="new-sprint-board" @click="creating = 'sprint'">
          {{ $t('llc.boards.newSprint') }}
        </BaseButton>
        <BaseButton v-if="isLoading || error || boards.length" variant="primary" @click="creating = 'kanban'">
          {{ $t('llc.boards.newKanban') }}
        </BaseButton>
      </template>
    </PageHeader>

    <p v-if="isLoading" class="m-0 text-autobot-text-secondary" role="status">{{ $t('llc.boards.loading') }}</p>
    <BaseAlert v-else-if="error" variant="error" :message="$t('llc.boards.loadFailed')" data-testid="boards-load-error">
      <template #actions>
        <BaseButton variant="secondary" size="sm" @click="listBoards">{{ $t('llc.board.retry') }}</BaseButton>
      </template>
    </BaseAlert>
    <ListEmptyState
      v-else-if="!boards.length"
      icon="columns"
      :title="$t('llc.boards.empty')"
      :message="$t('llc.boards.emptyHint')"
      :action-label="$t('llc.boards.newKanban')"
      data-testid="boards-empty"
      @action="creating = 'kanban'"
    />
    <nav v-else class="grid grid-cols-[repeat(auto-fill,minmax(13rem,1fr))] gap-3" :aria-label="$t('llc.boards.title')">
      <BoardTile v-for="b in boards" :key="b.id" :board="b" :company-id="companyId" @rename="renaming = b" />
    </nav>

    <BoardCreateModal v-if="creating" :kind="creating" :company-id="companyId" @close="creating = null" @created="openCreated" />
    <BoardRenameModal v-if="renaming" :board="renaming" @close="renaming = null" @renamed="onRenamed" />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { BaseAlert, BaseButton, PageHeader } from '@autobot/ui'
import BoardCreateModal from '@/components/llc/BoardCreateModal.vue'
import BoardRenameModal from '@/components/llc/BoardRenameModal.vue'
import BoardTile from '@/components/llc/BoardTile.vue'
import ListEmptyState from '@/components/llc/ListEmptyState.vue'
import { useKanbanBoardsApi, type BoardSummary } from '@/composables/llc/useKanbanBoardsApi'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const { boards, isLoading, error, listBoards } = useKanbanBoardsApi()

const companyId = computed(() => route.params.companyId as string)
const creating = ref<BoardSummary['type'] | null>(null)
const renaming = ref<BoardSummary | null>(null)

const subtitle = computed(() => {
  const count = boards.value.length
  const kinds = t('llc.boards.kinds')
  return count ? `${t('llc.boards.count', { count }, count)} · ${kinds}` : kinds
})

function openCreated(board: BoardSummary): void {
  creating.value = null
  void router.push({
    name: board.type === 'sprint' ? 'llc-sprint-board' : 'llc-kanban-board',
    params: { companyId: companyId.value, boardId: board.id },
  })
}

function onRenamed(updated: BoardSummary): void {
  boards.value = boards.value.map((b) => (b.id === updated.id ? { ...b, name: updated.name, updated_at: updated.updated_at } : b))
  renaming.value = null
}

onMounted(listBoards)
</script>

<style scoped>
/* The page has its own padding and no bar behind the title. */
.boards-header {
  --aui-page-header-px: 0;
  --aui-page-header-py: 0;
  --aui-page-header-bg: transparent;
  --aui-page-header-border: transparent;
}
</style>
