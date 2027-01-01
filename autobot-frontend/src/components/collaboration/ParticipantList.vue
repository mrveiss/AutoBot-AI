<script setup lang="ts">
import { BaseAvatar } from '@autobot/ui'
/**
 * Participant List Component
 *
 * Issue #3986: Connect ParticipantList to session API for real role data
 * Issue #4037: Virtual scrolling for large participant lists
 *
 * Displays list of session participants with their roles and permissions.
 * Allows session owner to manage participant access levels.
 * Fetches real role and permission data from session API instead of mocking.
 * Uses virtual scrolling for efficient rendering of large participant lists.
 */

import { computed, ref, watch, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useSessionCollaboration, type UserPresence } from '@/composables/useSessionCollaboration'
import { useChatStore } from '@/stores/useChatStore'
import { useVirtualList } from '@/composables/useVirtualList'
import { useExpansion } from '@/composables/useExpansion'
import { apiService, type ParticipantResponse } from '@/services/api'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('ParticipantList')
const { t } = useI18n()
const chatStore = useChatStore()
const { sessionPresence, myPresence, isConnected } = useSessionCollaboration()

// Props
const props = defineProps<{
  /** Show compact view */
  compact?: boolean
  /** Allow role management (owner only) */
  allowManagement?: boolean
}>()

// Emits
const emit = defineEmits<{
  invite: []
  removeParticipant: [userId: string]
  changeRole: [userId: string, role: 'owner' | 'collaborator' | 'viewer']
}>()

// Local state
const { isExpanded: isRoleMenuOpen, expand: openRoleMenu, collapseAll: closeAllRoleMenus } = useExpansion<string>()
const removingUserId = ref<string | null>(null)
const isLoadingParticipants = ref(false)
const participantRoles = ref<Map<string, ParticipantResponse>>(new Map())

// Current user is owner
const isOwner = computed(() => {
  const session = chatStore.currentSession
  return session?.owner?.id === myPresence.value?.userId
})

// Participant with role data (fetched from API)
interface ParticipantWithRole extends UserPresence {
  role: 'owner' | 'collaborator' | 'viewer'
  email?: string
  joinedAt: Date
  id: string
}

// Fetch real role data from session API
const fetchParticipantRoles = async () => {
  const sessionId = chatStore.currentSession?.id
  if (!sessionId) {
    logger.warn('[Issue #3986] No current session ID for fetching participant roles')
    return
  }

  isLoadingParticipants.value = true
  try {
    const response = await apiService.getSessionParticipants(sessionId)
    logger.debug('[Issue #3986] Fetched participant roles from API', response)

    // Map API responses to a lookup table
    participantRoles.value.clear()
    response.participants.forEach(participant => {
      participantRoles.value.set(participant.user_id, participant)
    })
  } catch (error) {
    logger.error('[Issue #3986] Failed to fetch participant roles:', error)
  } finally {
    isLoadingParticipants.value = false
  }
}

// Map presence data with real roles from API
const participantsWithRoles = computed<ParticipantWithRole[]>(() => {
  return sessionPresence.value.map(p => {
    const roleData = participantRoles.value.get(p.userId)
    const role: 'owner' | 'collaborator' | 'viewer' = roleData?.permission === 'owner' ? 'owner' :
                  roleData?.permission === 'editor' ? 'collaborator' :
                  'viewer'

    return {
      ...p,
      id: p.userId,
      role,
      email: `${p.username}@example.com`,
      joinedAt: new Date()
    }
  })
})

// Virtual scrolling composable - Issue #4037
// A participant has a slot of 140px; the row in it is lower, and lower still in the compact view
const ROW_HEIGHT = 140
const { containerRef, visibleItems, totalHeight } = useVirtualList<ParticipantWithRole>(participantsWithRoles, ROW_HEIGHT, 2)

// The menu of the last participant reaches past the end of the list, so the list makes room for it (#24015)
const listHeight = computed(() => {
  const last = participantsWithRoles.value.at(-1)
  return totalHeight.value + (last && isRoleMenuOpen(last.userId) ? ROW_HEIGHT : 0)
})

// Get role badge styling
const getRoleBadge = (role: ParticipantWithRole['role']): { color: string; label: string } => {
  switch (role) {
    case 'owner':
      return { color: 'bg-purple-500/20 text-purple-400 border-purple-500/30', label: t('collaboration.participants.roleOwner') }
    case 'collaborator':
      return { color: 'bg-blue-500/20 text-blue-400 border-blue-500/30', label: t('collaboration.participants.roleEditor') }
    case 'viewer':
      return { color: 'bg-autobot-bg-tertiary text-autobot-text-muted border-autobot-border', label: t('collaboration.participants.roleViewer') }
  }
}



// Toggle role menu
const toggleRoleMenu = (userId: string) => {
  if (!props.allowManagement || !isOwner.value) return
  const wasOpen = isRoleMenuOpen(userId)
  closeAllRoleMenus()
  if (!wasOpen) openRoleMenu(userId)
}

// The open menu floats over the rows below, so it closes when the focus moves on from it
const closeMenuOnLeave = (event: FocusEvent) => {
  const next = event.relatedTarget as Node | null
  if (!(event.currentTarget as HTMLElement).contains(next)) closeAllRoleMenus()
}

const closeMenuToBadge = (event: KeyboardEvent) => {
  ;(event.currentTarget as HTMLElement).querySelector<HTMLButtonElement>('.role-badge')?.focus()
  closeAllRoleMenus()
}

// Change participant role
const changeRole = (userId: string, newRole: 'owner' | 'collaborator' | 'viewer') => {
  emit('changeRole', userId, newRole)
  closeAllRoleMenus()
}

// Remove participant
const removeParticipant = (userId: string) => {
  if (!window.confirm(t('collaboration.participants.removeConfirm'))) return
  removingUserId.value = userId
  emit('removeParticipant', userId)
  setTimeout(() => {
    removingUserId.value = null
  }, 1000)
}

// Invite new participant
const inviteParticipant = () => {
  emit('invite')
}

// Fetch participant roles when session changes or component mounts
onMounted(() => {
  fetchParticipantRoles()
})

watch(
  () => chatStore.currentSession?.id,
  () => {
    fetchParticipantRoles()
  }
)

// Refetch when session presence changes (e.g., someone joins/leaves)
watch(
  () => sessionPresence.value.length,
  () => {
    fetchParticipantRoles()
  }
)
</script>

<template>
  <div class="participant-list" :class="{ 'compact-mode': compact }">
    <!-- Header -->
    <div class="flex items-center justify-between mb-3">
      <div class="flex items-center gap-2">
        <h3 class="text-sm font-semibold text-autobot-text-primary">
          {{ $t('collaboration.participants.title') }}
        </h3>
        <span
          v-if="isConnected"
          class="px-2 py-0.5 text-xs rounded-full bg-autobot-bg-tertiary text-autobot-text-muted"
        >
          {{ participantsWithRoles.length }}
        </span>
        <span
          v-if="isLoadingParticipants"
          class="px-2 py-0.5 text-xs rounded-full bg-blue-500/10 text-blue-400 animate-pulse"
          :title="$t('collaboration.participants.loadingRoles')"
        >
          <i class="bi bi-hourglass-split mr-1" />
          {{ $t('collaboration.participants.loading') }}
        </span>
      </div>
      <button
        v-if="isOwner && allowManagement"
        class="px-2 py-1 text-xs rounded bg-blue-500 hover:bg-blue-600 text-white transition-colors flex items-center gap-1"
        :aria-label="$t('collaboration.participants.inviteParticipant')"
        @click="inviteParticipant"
      >
        <i class="bi bi-person-plus" />
        <span v-if="!compact">{{ $t('collaboration.participants.invite') }}</span>
      </button>
    </div>

    <!-- Connection status banner -->
    <div
      v-if="!isConnected"
      class="mb-3 px-3 py-2 rounded bg-red-500/10 border border-red-500/20 text-autobot-error text-xs flex items-center gap-2"
      role="alert"
    >
      <i class="bi bi-exclamation-triangle" />
      <span>{{ $t('collaboration.participants.collaborationOffline') }}</span>
    </div>

    <!-- Participant list with virtual scrolling -->
    <div ref="containerRef" class="overflow-y-auto custom-scrollbar relative">
      <!-- Empty state -->
      <div
        v-if="participantsWithRoles.length === 0"
        class="text-center py-6 text-autobot-text-muted"
      >
        <i class="bi bi-people text-2xl mb-2" />
        <div class="text-sm">{{ $t('collaboration.participants.noParticipants') }}</div>
        <div class="text-xs">{{ $t('collaboration.participants.inviteToCollaborate') }}</div>
      </div>

      <!-- Virtualized participants list -->
      <div v-else :style="{ height: listHeight + 'px', position: 'relative' }">
        <TransitionGroup name="participant" class="space-y-2">
          <div
            v-for="virtualItem in visibleItems"
            :key="virtualItem.data.userId"
          :class="[
            'participant-item rounded-lg p-3 transition-all',
            virtualItem.data.userId === myPresence?.userId
              ? 'bg-blue-500/10 border border-blue-500/20'
              : 'bg-autobot-bg-tertiary/50 hover:bg-autobot-bg-tertiary',
            removingUserId === virtualItem.data.userId && 'opacity-50',
            isRoleMenuOpen(virtualItem.data.userId) && 'z-10'
          ]"
          :style="{ position: 'absolute', width: '100%', transform: `translateY(${virtualItem.offset}px)` }"
        >
          <div class="flex items-start gap-3">
            <!-- Avatar -->
            <div class="relative shrink-0">
              <BaseAvatar :name="virtualItem.data.username" size="lg" :variant="virtualItem.data.userId === myPresence?.userId ? 'primary' : 'neutral'" :status="virtualItem.data.status" decorative />
            </div>

            <!-- Info -->
            <div class="flex-1 min-w-0">
              <div class="flex items-center gap-2 mb-1">
                <span class="text-sm font-medium text-autobot-text-primary truncate">
                  {{ virtualItem.data.username }}
                </span>
                <span
                  v-if="virtualItem.data.userId === myPresence?.userId"
                  class="text-xs text-blue-400"
                >
                  {{ $t('collaboration.participants.you') }}
                </span>
              </div>
              <div v-if="!compact" class="text-xs text-autobot-text-muted truncate mb-1">
                {{ virtualItem.data.email }}
              </div>
              <div class="relative" @focusout="closeMenuOnLeave" @keydown.esc="closeMenuToBadge">
                <div class="flex items-center gap-2 flex-wrap">
                  <!-- Role badge -->
                  <button
                    :class="[
                      'role-badge px-2 py-0.5 text-xs rounded border',
                      getRoleBadge(virtualItem.data.role).color,
                      isOwner && allowManagement && virtualItem.data.userId !== myPresence?.userId
                        ? 'cursor-pointer hover:opacity-80'
                        : 'cursor-default'
                    ]"
                    :aria-label="$t('collaboration.participants.changeRoleFor', { name: virtualItem.data.username })"
                    @click="toggleRoleMenu(virtualItem.data.userId)"
                  >
                    {{ getRoleBadge(virtualItem.data.role).label }}
                    <i
                      v-if="isOwner && allowManagement && virtualItem.data.userId !== myPresence?.userId"
                      class="bi bi-chevron-down ml-1"
                    />
                  </button>

                  <!-- Status badge -->
                  <span class="text-xs text-autobot-text-muted">
                    {{ virtualItem.data.status }}
                  </span>

                  <!-- Current tab indicator -->
                  <span
                    v-if="virtualItem.data.currentTab"
                    class="text-xs text-autobot-text-muted flex items-center gap-1"
                  >
                    <i :class="`bi bi-${virtualItem.data.currentTab === 'chat' ? 'chat-dots' : virtualItem.data.currentTab}`" />
                    <span v-if="!compact">{{ virtualItem.data.currentTab }}</span>
                  </span>
                </div>

                <!-- Role menu dropdown -->
                <div
                  v-if="isRoleMenuOpen(virtualItem.data.userId)"
                  class="absolute left-0 right-0 top-full mt-2 z-10 bg-autobot-bg-secondary border border-autobot-border rounded-lg shadow-lg overflow-hidden"
                  role="menu"
                  @mousedown.prevent
                >
                  <button
                    v-for="role in ['collaborator', 'viewer'] as const"
                    :key="role"
                    class="w-full px-3 py-2 text-left text-xs hover:bg-autobot-bg-tertiary transition-colors text-autobot-text-primary"
                    :class="{ 'bg-autobot-bg-tertiary': virtualItem.data.role === role }"
                    role="menuitem"
                    @click="changeRole(virtualItem.data.userId, role)"
                  >
                    {{ getRoleBadge(role).label }}
                  </button>
                  <hr class="border-autobot-border">
                  <button
                    class="w-full px-3 py-2 text-left text-xs hover:bg-red-500/10 transition-colors text-autobot-error"
                    role="menuitem"
                    @click="removeParticipant(virtualItem.data.userId)"
                  >
                    <i class="bi bi-person-x mr-1" />
                    {{ $t('collaboration.participants.remove') }}
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
        </TransitionGroup>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* Participant animations */
.participant-enter-active {
  transition: all var(--duration-300) var(--ease-out);
}

.participant-leave-active {
  transition: all var(--duration-200) var(--ease-in);
}

.participant-enter-from {
  opacity: 0;
  transform: translateY(-10px);
}

.participant-leave-to {
  opacity: 0;
  transform: translateX(20px);
}

.participant-move {
  transition: transform var(--duration-300) var(--ease-out);
}

/* Custom scrollbar */
.custom-scrollbar::-webkit-scrollbar {
  width: 6px;
}

.custom-scrollbar::-webkit-scrollbar-track {
  background: transparent;
}

.custom-scrollbar::-webkit-scrollbar-thumb {
  background: rgba(156, 163, 175, 0.3);
  border-radius: var(--radius-default);
}

.custom-scrollbar::-webkit-scrollbar-thumb:hover {
  background: rgba(156, 163, 175, 0.5);
}
</style>
