<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BoardAddCardModal — the backlog's create form, fixed to the board's project (and sprint) and named
  after the column the card is added to (#12695).
-->
<template>
  <BacklogCreateModal
    :model-value="true"
    project-fixed
    :title="t('llc.board.addCardTo', { column: column.name })"
    :hint="hint"
    :company-id="companyId"
    :projects="projects"
    :loading-projects="false"
    :default-project-id="projectId"
    :sprint-id="sprintId"
    @close="emit('close')"
    @created="emit('created', $event)"
  />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import BacklogCreateModal from '@/components/llc/BacklogCreateModal.vue'
import type { BoardColumn } from '@/composables/llc/useReviewDrop'
import type { WorkItem } from '@/views/llc/workItemTypes'

const props = defineProps<{ column: BoardColumn; companyId: string; projectId: string; sprintId?: string }>()
const emit = defineEmits<{ close: []; created: [item: WorkItem] }>()
const { t } = useI18n()

const projects = computed(() => [{ id: props.projectId, name: '' }])
// A new item starts in the backlog; say so where the card then has to be moved.
const hint = computed(() =>
  props.column.status_filter?.[0] === 'backlog' ? '' : t('llc.board.addCardHint', { column: props.column.name }),
)
</script>
