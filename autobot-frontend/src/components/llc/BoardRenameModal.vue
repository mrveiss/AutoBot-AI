<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BoardRenameModal — gives a board another name (#12695). Its type, project and sprint stay as they are.
-->
<template>
  <BaseModal
    :model-value="true"
    :close-label="t('ui.modal.closeDialog')"
    :title="t('llc.boards.rename')"
    size="sm"
    :locked="saving"
    @close="emit('close')"
  >
    <form class="flex flex-col gap-4" @submit.prevent="submit">
      <BaseInput v-model="name" :label="t('llc.boards.nameLabel')" required data-autofocus data-testid="board-name" />
      <BaseAlert v-if="error" variant="error" :message="error" data-testid="board-rename-failed" />
    </form>

    <template #actions>
      <BaseButton variant="secondary" :disabled="saving" @click="emit('close')">{{ t('common.cancel') }}</BaseButton>
      <BaseButton variant="primary" :disabled="!canSave" data-testid="board-rename-save" @click="submit">{{ t('common.save') }}</BaseButton>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseInput, BaseModal, httpErrorText } from '@autobot/ui'
import { useKanbanBoardsApi, type BoardSummary } from '@/composables/llc/useKanbanBoardsApi'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{ board: BoardSummary }>()
const emit = defineEmits<{ close: []; renamed: [board: BoardSummary] }>()

const { t } = useI18n()
const logger = createLogger('BoardRenameModal')
const { renameBoard } = useKanbanBoardsApi()

const name = ref(props.board.name)
const saving = ref(false)
const error = ref('')

const trimmed = computed(() => name.value.trim())
const canSave = computed(() => !saving.value && !!trimmed.value && trimmed.value !== props.board.name)

async function submit(): Promise<void> {
  if (!canSave.value) return
  saving.value = true
  error.value = ''
  try {
    emit('renamed', await renameBoard(props.board.id, trimmed.value))
  } catch (err) {
    logger.error('Failed to rename the board', err)
    error.value = httpErrorText(err, t('llc.boards.renameFailed'))
  } finally {
    saving.value = false
  }
}
</script>
