<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BoardAddCardButton — the "add card" action in a board column's header (#12695).
-->
<template>
  <BaseButton
    variant="ghost"
    size="xs"
    :aria-label="t('llc.board.addCardTo', { column: column.name })"
    :title="t('llc.board.addCardTo', { column: column.name })"
    :data-row-control="`add:${column.id}`"
  >
    <Icon name="plus" size="sm" />
  </BaseButton>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { BaseButton } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import type { BoardColumn } from '@/composables/llc/useReviewDrop'

defineProps<{ column: BoardColumn }>()
const { t } = useI18n()
</script>
