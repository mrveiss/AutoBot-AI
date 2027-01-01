<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!--
  The title cell of a backlog row (#24511): the title is the keyboard way to open the item, and two buttons
  move it without a pointer. `data-row-control` is how BacklogView finds a control again to focus it.
  The row itself opens on click and drags, so nothing clicked here reaches it.
-->
<template>
  <div class="title-cell" @click.stop>
    <BaseButton
      variant="link"
      size="sm"
      class="title-open"
      :data-row-control="`open:${item.id}`"
      @click="emit('open')"
    >{{ item.title }}</BaseButton>
    <span class="row-move">
      <!-- aria-disabled, not disabled: focus stays on the button at the first or last row. -->
      <BaseButton
        v-for="move in MOVES"
        :key="move.control"
        variant="ghost"
        size="xs"
        :data-row-control="`${move.control}:${item.id}`"
        :aria-label="t(move.labelKey, { title: item.title })"
        :title="t(move.labelKey, { title: item.title })"
        :aria-disabled="busy || !can[move.control] ? 'true' : undefined"
        @click="can[move.control] && emit('move', move.step, `${move.control}:${item.id}`)"
      ><Icon :name="move.icon" aria-hidden="true" /></BaseButton>
    </span>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import type { WorkItem } from '@/views/llc/workItemTypes'

const props = defineProps<{
  item: WorkItem
  canMoveUp: boolean
  canMoveDown: boolean
  /** A new order is being saved: no further move until the server has answered. */
  busy: boolean
}>()

const emit = defineEmits<{
  open: []
  move: [step: -1 | 1, control: string]
}>()

const { t } = useI18n()

const MOVES = [
  { control: 'up', step: -1, icon: 'chevron-up', labelKey: 'llc.backlog.moveUp' },
  { control: 'down', step: 1, icon: 'chevron-down', labelKey: 'llc.backlog.moveDown' },
] as const

const can = computed(() => ({ up: props.canMoveUp, down: props.canMoveDown }))
</script>

<style scoped>
.title-cell {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--spacing-2);
}

.title-cell .title-open {
  justify-content: flex-start;
  text-align: start;
}

.row-move {
  display: inline-flex;
  flex-shrink: 0;
  gap: var(--spacing-1);
}
</style>
