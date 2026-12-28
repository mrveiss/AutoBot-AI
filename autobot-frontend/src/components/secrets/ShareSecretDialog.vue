<script setup lang="ts">
/**
 * Share Secret Dialog Component
 *
 * Issue #874: Frontend Collaborative Session UI (#608 Phase 6)
 *
 * Modal for sharing secrets with session participants.
 */

import { ref, computed } from 'vue'
import { useSessionCollaboration } from '@/composables/useSessionCollaboration'
import { useBatchSelection } from '@/composables/useBatchSelection'
import { BaseAvatar, BaseModal } from '@autobot/ui'

const { sessionPresence, shareSecretWithSession } = useSessionCollaboration()

// Props
const props = defineProps<{
  modelValue: boolean
  secretId: string
  secretName: string
  secretType: string
}>()

// Emits
const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  shared: []
}>()

// Local state
const sharing = ref(false)

// Available participants (excluding self)
const participants = computed(() => sessionPresence.value)

// Selection: keyed on userId. The previous bespoke `ref(new Set())` mutated
// the Set in place via .add()/.delete(), which Vue does not track — clicks
// failed to update the highlight class. The composable replaces the Set on
// every mutation, fixing reactivity.
const selection = useBatchSelection<typeof participants.value[number], string>(
  participants,
  (p) => p.userId
)

// Share secret
const share = async () => {
  sharing.value = true
  try {
    const participantIds = selection.selectedItems.value.map(p => p.userId)
    const success = await shareSecretWithSession(props.secretId, participantIds)
    if (success) {
      emit('shared')
      closeDialog()
    }
  } finally {
    sharing.value = false
  }
}

// Close dialog
const closeDialog = () => {
  emit('update:modelValue', false)
  setTimeout(() => {
    selection.clear()
  }, 300)
}

</script>

<template>
  <BaseModal
    :model-value="props.modelValue"
    :title="$t('secrets.share.title')"
    size="sm"
    :close-label="$t('ui.modal.closeDialog')"
    @update:model-value="closeDialog"
  >
    <div class="space-y-4">
      <!-- Secret info -->
      <div class="px-3 py-2 bg-autobot-bg-secondary rounded border border-autobot-border">
        <div class="text-xs text-autobot-text-muted mb-1">{{ $t('secrets.share.secretLabel') }}</div>
        <div class="text-sm font-medium text-autobot-text-primary">{{ props.secretName }}</div>
        <div class="text-xs text-autobot-text-muted">{{ props.secretType }}</div>
      </div>

      <!-- Participant selection -->
      <div>
        <label class="block text-sm font-medium text-autobot-text-secondary mb-2">
          {{ $t('secrets.share.shareWithParticipants') }}
        </label>
        <div class="max-h-48 overflow-y-auto space-y-2 custom-scrollbar">
          <button
            v-for="participant in participants"
            :key="participant.userId"
            :class="[
              'w-full flex items-center gap-3 p-3 rounded-lg transition-colors border',
              selection.isSelected(participant)
                ? 'bg-blue-500/20 border-blue-500/30'
                : 'bg-autobot-bg-secondary border-autobot-border hover:bg-autobot-bg-tertiary'
            ]"
            @click="selection.toggle(participant)"
          >
            <BaseAvatar :name="participant.username" size="md" decorative />
            <div class="flex-1 text-left">
              <div class="text-sm font-medium text-autobot-text-primary">
                {{ participant.username }}
              </div>
              <div class="text-xs text-autobot-text-muted">
                {{ participant.status }}
              </div>
            </div>
            <i
              v-if="selection.isSelected(participant)"
              class="bi bi-check-circle-fill text-blue-400"
            />
          </button>

          <!-- Empty state -->
          <div
            v-if="participants.length === 0"
            class="text-center py-6 text-autobot-text-muted"
          >
            <i class="bi bi-people text-2xl mb-2" />
            <div class="text-sm">{{ $t('secrets.share.noParticipants') }}</div>
          </div>
        </div>
      </div>
    </div>

    <template #actions>
      <button
        class="px-4 py-2 text-sm rounded bg-autobot-bg-secondary hover:bg-autobot-bg-tertiary text-autobot-text-primary transition-colors"
        @click="closeDialog"
      >
        {{ $t('secrets.share.cancel') }}
      </button>
      <button
        class="px-4 py-2 text-sm rounded bg-blue-500 hover:bg-blue-600 text-white transition-colors disabled:opacity-50 flex items-center gap-2"
        :disabled="selection.selectedCount.value === 0 || sharing"
        @click="share"
      >
        <i v-if="sharing" class="bi bi-arrow-repeat animate-spin" />
        <span>{{ sharing ? $t('secrets.share.sharing') : $t('secrets.share.shareSecret') }}</span>
      </button>
    </template>
  </BaseModal>
</template>

<style scoped>
.custom-scrollbar::-webkit-scrollbar {
  width: 4px;
}

.custom-scrollbar::-webkit-scrollbar-track {
  background: transparent;
}

.custom-scrollbar::-webkit-scrollbar-thumb {
  background: rgba(156, 163, 175, 0.3);
  border-radius: var(--radius-xs);
}
</style>
