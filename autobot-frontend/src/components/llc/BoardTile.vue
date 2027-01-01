<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BoardTile — one board in the list: a link to it, and beside the link the menu with what can be done
  to it (docs/design/mockups/refined-ui/screens/Boards.dc.html, #12695).
-->
<template>
  <div class="relative flex">
    <router-link
      :to="to"
      class="flex min-w-0 flex-1 flex-col gap-1.5 rounded-md border border-autobot-border bg-autobot-bg-surface px-3.5 py-3 text-autobot-text-primary! no-underline! hover:border-autobot-primary"
      data-testid="board-link"
    >
      <span class="flex items-center gap-2 pe-9">
        <strong class="min-w-0 grow truncate text-sm font-semibold">{{ board.name }}</strong>
        <BaseBadge size="sm" :variant="board.type === 'sprint' ? 'warning' : 'info'" :title="t(TYPE_KEYS[board.type].hint)">
          {{ t(TYPE_KEYS[board.type].label) }}
        </BaseBadge>
      </span>
      <span class="text-xs text-autobot-text-secondary">{{ t('llc.boards.created', { date: created }) }}</span>
    </router-link>
    <BaseDropdownMenu :items="menuItems" size="sm" align="end" @select="onSelect">
      <template #trigger>
        <BaseButton
          ref="menuButton"
          class="absolute end-2 top-2"
          variant="ghost"
          size="xs"
          :aria-label="t('llc.boards.actionsFor', { name: board.name })"
          data-testid="board-actions"
        >
          <Icon name="ellipsis-h" />
        </BaseButton>
      </template>
    </BaseDropdownMenu>
    <BoardRenameModal v-if="renaming" :board="board" @close="endRename" @renamed="onRenamed" />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge, BaseButton, BaseDropdownMenu, type MenuItem } from '@autobot/ui'
import BoardRenameModal from '@/components/llc/BoardRenameModal.vue'
import Icon from '@/components/ui/Icon.vue'
import type { BoardSummary } from '@/composables/llc/useKanbanBoardsApi'
import { createDateFormatter } from '@/utils/formatHelpers'

const TYPE_KEYS = {
  kanban: { label: 'llc.boards.typeKanban', hint: 'llc.boards.typeKanbanHint' },
  sprint: { label: 'llc.boards.typeSprint', hint: 'llc.boards.typeSprintHint' },
} as const

const props = defineProps<{ board: BoardSummary; companyId: string }>()
const emit = defineEmits<{ renamed: [board: BoardSummary] }>()

const { t } = useI18n()
const formatDate = createDateFormatter({ kind: 'date', emptyText: '—', invalidText: '—' })

const created = computed(() => formatDate(props.board.created_at))
const to = computed(() => ({
  name: props.board.type === 'sprint' ? 'llc-sprint-board' : 'llc-kanban-board',
  params: { companyId: props.companyId, boardId: props.board.id },
}))
const menuItems = computed<MenuItem[]>(() => [{ key: 'rename', label: t('llc.boards.rename') }])

const menuButton = ref<InstanceType<typeof BaseButton> | null>(null)
const renaming = ref(false)

function onSelect(key: string): void {
  if (key === 'rename') renaming.value = true
}

/** The dialog was opened from a menu item that is gone by now, so focus goes back to the menu button. */
async function endRename(): Promise<void> {
  renaming.value = false
  await nextTick()
  const button: unknown = menuButton.value?.$el
  if (button instanceof HTMLElement) button.focus()
}

function onRenamed(updated: BoardSummary): void {
  emit('renamed', updated)
  void endRename()
}
</script>
