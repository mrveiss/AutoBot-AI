<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!--
  One card of the Kanban and sprint boards (#24530): what it shows, how it is dragged, opened and moved.
  A click anywhere opens it; the title link is the keyboard way in, the menu the pointerless way to move it.
  No `card-title`, `card-header` or `card-footer` class here: `assets/css/components.css` styles those
  names for page panels.
-->
<template>
  <div
    class="work-card flex cursor-grab flex-col gap-1.5 rounded-md border border-autobot-border bg-autobot-bg-surface px-3 py-2.5 hover:shadow-md active:cursor-grabbing aria-busy:opacity-60"
    :draggable="!busy"
    :aria-busy="busy"
    @dragstart="emit('dragstart')"
    @click="emit('open')"
  >
    <div class="flex items-center justify-between gap-2">
      <span class="font-mono text-xs text-autobot-text-secondary">{{ item.identifier }}</span>
      <WorkItemBadge kind="type" :value="item.type" size="sm" />
      <span
        v-if="item.linked_pr_urls?.length"
        class="pr-badge cursor-help text-xs opacity-80 hover:opacity-100"
        :title="t('llc.kanban.prLinked', { count: item.linked_pr_urls.length })"
      >🔗</span>
    </div>
    <p class="m-0 text-sm leading-snug">
      <WorkItemTitleLink
        :item="item"
        class="p-0! justify-start! text-start font-normal! text-autobot-text-primary!"
        @open="emit('open')"
      />
    </p>
    <div class="flex items-center gap-2">
      <WorkItemBadge kind="priority" :value="item.priority" variant="dot" size="sm" />
      <span v-if="item.story_points" class="rounded bg-autobot-bg-elevated px-1.5 text-xs font-semibold">
        {{ item.story_points }}
      </span>
      <span class="ms-auto flex items-center gap-1">
        <BaseAvatar v-if="item.assignee_name" class="card-avatar" :name="item.assignee_name" size="xs" variant="primary" />
        <BoardCardMoveMenu
          :card="item"
          :columns="columns"
          :busy="busy"
          @move="(columnId: string) => emit('move', columnId)"
          @toggle="(open: boolean) => emit('toggle', open)"
        />
      </span>
    </div>
    <span v-if="busy" class="text-center text-xs text-autobot-text-secondary" role="status">
      {{ t('llc.kanban.moving') }}
    </span>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { BaseAvatar } from '@autobot/ui'
import BoardCardMoveMenu from '@/components/llc/BoardCardMoveMenu.vue'
import WorkItemBadge from '@/components/llc/WorkItemBadge.vue'
import WorkItemTitleLink from '@/components/llc/WorkItemTitleLink.vue'
import type { BoardCard } from '@/views/llc/workItemTypes'

defineProps<{
  item: BoardCard
  /** This card's move is being saved: it is neither dragged nor moved until the server has answered. */
  busy: boolean
  /** The columns the card can be sent to. */
  columns: Array<{ id: string; name: string }>
}>()

const emit = defineEmits<{
  open: []
  dragstart: []
  move: [columnId: string]
  toggle: [open: boolean]
}>()

const { t } = useI18n()
</script>
