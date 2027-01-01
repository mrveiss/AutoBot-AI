<template>
  <!-- Mounted when asked: dialogs share one layer, so the later teleport is on top (#22023). -->
  <BaseModal
    v-if="dialogVisible"
    :model-value="dialogVisible"
    :title="dialogOptions?.title ?? ''"
    role="alertdialog"
    size="sm"
    :width="420"
    :scrollable="false"
    :show-close="false"
    :close-label="t('ui.modal.closeDialog')"
    @update:model-value="_resolve(false)"
  >
    <p class="confirm-message">{{ dialogOptions?.message }}</p>
    <template #actions>
      <BaseButton variant="secondary" @click="_resolve(false)">
        {{ t('common.cancel') }}
      </BaseButton>
      <BaseButton variant="error" @click="_resolve(true)">
        {{ t('common.confirm') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { BaseButton, BaseModal } from '@autobot/ui'
import { useConfirmDialog } from '@/composables/useConfirmDialog'

const { t } = useI18n()
const { dialogVisible, dialogOptions, _resolve } = useConfirmDialog()
</script>

<style scoped>
.confirm-message {
  margin: var(--spacing-0);
  font-size: var(--text-sm);
  color: var(--text-secondary);
}
</style>
