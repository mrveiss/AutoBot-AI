<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!--
  The title cell of a backlog row (#24511): the title is the keyboard way to open the item, and two buttons
  move it without a pointer. `data-row-control` is how BacklogView finds a control again to focus it.
  The title is a link, not a button, because Firefox starts no row drag from inside a button. It leads to the
  item's deep link; a plain click opens in place, a modified one is left to the browser.
  Clicks on the controls stop there; a click beside them opens through the row.
-->
<template>
  <div class="flex items-center justify-between gap-2">
    <BaseButton
      as="a"
      variant="link"
      size="sm"
      draggable="false"
      :href="`?${TASK_QUERY_KEY}=${encodeURIComponent(item.id)}`"
      :data-row-control="`open:${item.id}`"
      @click.stop="onTitleClick"
    ><span class="block text-start">{{ item.title }}</span></BaseButton>
    <span class="inline-flex shrink-0 gap-1" @click.stop>
      <!-- aria-disabled, not disabled: focus stays on the button at the first or last row. -->
      <BaseButton
        v-for="move in MOVES"
        :key="move.control"
        variant="ghost"
        size="xs"
        :data-row-control="`${move.control}:${item.id}`"
        :aria-label="t(move.labelKey, { title: item.title })"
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
import { TASK_QUERY_KEY } from '@/composables/workflow/workflowDeepLink'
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

/** Ctrl, meta, shift or alt asks the browser for a new tab or window; a middle click sends no `click`. */
function onTitleClick(event: MouseEvent) {
  if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
  event.preventDefault()
  emit('open')
}

const can = computed(() => ({ up: props.canMoveUp, down: props.canMoveDown }))
</script>
