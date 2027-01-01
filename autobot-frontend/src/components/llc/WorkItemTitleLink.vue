<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!--
  A work item's title as the keyboard way to open it, on a backlog row (#24511) and a board card (#24517).
  `data-row-control` is how a view finds the control again to focus it.
  The title is a link, not a button, because Firefox starts no drag from inside a button. It leads to the
  item's deep link on the page it is on (the backlog and both boards read it); a plain click opens in place, a modified one is left to the browser.
  The click stops here, so the row or card around it does not open the item a second time.
-->
<template>
  <BaseButton
    as="a"
    variant="link"
    size="sm"
    draggable="false"
    :href="`?${TASK_QUERY_KEY}=${encodeURIComponent(item.id)}`"
    :data-row-control="`open:${item.id}`"
    @click.stop="onClick"
  ><span class="block text-start">{{ item.title }}</span></BaseButton>
</template>

<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
import { TASK_QUERY_KEY } from '@/composables/workflow/workflowDeepLink'

defineProps<{ item: { id: string; title: string } }>()

const emit = defineEmits<{ open: [] }>()

/** Ctrl, meta, shift or alt asks the browser for a new tab or window; a middle click sends no `click`. */
function onClick(event: MouseEvent) {
  if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
  event.preventDefault()
  emit('open')
}
</script>
