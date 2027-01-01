<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!--
  Moving a board card without a pointer (#24517): a menu on the card that lists the other columns.
  A menu and not a select: choosing is an action, and arrow keys only walk the list, they move nothing.
  Clicks stop here, so the card under the menu does not open.
-->
<template>
  <div v-if="items.length > 0" class="flex justify-end" @click.stop>
    <BaseDropdownMenu
      :items="items"
      size="sm"
      align="end"
      @select="(columnId: string) => emit('move', columnId)"
      @update:open="(open: boolean) => emit('toggle', open)"
    >
      <template #trigger>
        <BaseButton
          variant="ghost"
          size="xs"
          :data-row-control="`move:${card.id}`"
          :aria-label="t('llc.board.moveCard', { title: card.title })"
          :aria-disabled="busy ? 'true' : undefined"
        ><Icon name="ellipsis-h" aria-hidden="true" /></BaseButton>
      </template>
    </BaseDropdownMenu>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton, BaseDropdownMenu, type MenuItem } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'

const props = defineProps<{
  card: { id: string; title: string }
  /** The columns the card can be sent to. */
  columns: Array<{ id: string; name: string }>
  /** This card's move is being saved: no further move until the server has answered. */
  busy: boolean
}>()

const emit = defineEmits<{ move: [columnId: string]; toggle: [open: boolean] }>()

const { t } = useI18n()

const items = computed<MenuItem[]>(() =>
  props.columns.map(column => ({ key: column.id, label: column.name, disabled: props.busy })),
)
</script>
