<template>
  <BaseModal
    :close-label="t('ui.modal.closeDialog')"
    :model-value="isOpen"
    :title="$t('knowledge.share.title', { name: factTitle })"
    size="md"
    :locked="saving"
    @close="closeDialog"
  >
    <template #title>
      <span class="modal-title-inner">
        <Icon name="share-alt" /> {{ $t('knowledge.share.title', { name: factTitle }) }}
      </span>
    </template>

        <p class="mt-0 text-sm text-[var(--text-secondary)]">
          {{ $t('knowledge.share.visibleTo', { scope: $t(scopeLabel) }) }}
        </p>
        <BaseAlert v-if="!addable" variant="info" :message="$t('knowledge.share.wideScope')" />
        <template v-else>
        <!-- Search for users/groups -->
        <div class="search-section">
          <label for="share-search">{{ $t('knowledge.share.shareWith') }}</label>
          <div class="search-input-wrapper">
            <Icon name="search" class="search-icon" />
            <input
              id="share-search"
              ref="searchInput"
              v-model="searchQuery"
              type="text"
              :placeholder="$t('knowledge.share.searchPlaceholder')"
              class="search-input"
              @input="handleSearch"
            />
          </div>
        </div>

        <!-- Search results; the status region stays, so a change in it is announced -->
        <div role="status">
          <div v-if="searching" class="search-status">
            <Icon name="spinner" class="animate-spin" />
            {{ $t('knowledge.share.searching') }}
          </div>
          <div v-else-if="searchError" class="search-status search-status--error">
            <Icon name="exclamation-circle" />
            {{ searchError }}
          </div>
          <div v-else-if="showNoResults" class="search-status">
            {{ $t('knowledge.share.noResults') }}
          </div>
          <span v-else-if="searchResults.length > 0" class="sr-only">
            {{ $t('knowledge.share.resultCount', { count: searchResults.length }, searchResults.length) }}
          </span>
        </div>
        <div v-if="searchResults.length > 0" class="search-results">
          <button
            v-for="result in searchResults"
            :key="`${result.type}-${result.id}`"
            type="button"
            class="search-result-item w-full border-0 bg-transparent text-start"
            :disabled="saving"
            @click="addEntity(result)"
          >
            <Icon :name="result.type === 'user' ? 'user' : 'users'" />
            <span class="result-name">{{ result.name }}</span>
            <span class="result-type">{{ result.type === 'user' ? $t('knowledge.share.user') : $t('knowledge.share.team') }}</span>
          </button>
        </div>

        <!-- Current access list -->
        <div class="current-access">
          <h4>{{ $t('knowledge.share.currentAccess') }}</h4>
          <div v-if="currentAccess.length === 0" class="empty-state">
            {{ $t('knowledge.share.noAccess') }}
          </div>
          <div v-else class="access-list">
            <div
              v-for="access in currentAccess"
              :key="`${access.type}-${access.id}`"
              class="access-item"
            >
              <div class="access-info">
                <Icon :name="access.type === 'user' ? 'user' : 'users'" />
                <span class="access-name">{{ access.name }}</span>
                <span class="access-type">{{ access.type === 'user' ? $t('knowledge.share.user') : $t('knowledge.share.team') }}</span>
              </div>
              <div class="access-controls">
                <button
                  type="button"
                  class="remove-button"
                  :disabled="saving"
                  @click="removeEntity(access)"
                  :aria-label="$t('knowledge.share.removeAccessFor', { name: access.name })"
                >
                  <Icon name="trash-alt" />
                </button>
              </div>
            </div>
          </div>
        </div>
        </template>

        <BaseAlert v-if="saveFailed" variant="error" :message="$t('knowledge.share.saveFailed')" />

    <template #actions>
        <BaseButton variant="secondary" :disabled="saving" @click="closeDialog">
          {{ $t('knowledge.share.cancel') }}
        </BaseButton>
        <BaseButton
          v-if="addable"
          @click="saveChanges"
          :disabled="saving || !unsettled"
        >
          <Icon v-if="saving" name="spinner" class="animate-spin" />
          <Icon v-else name="save" />
          {{ saving ? $t('knowledge.share.saving') : $t('knowledge.share.saveChanges') }}
        </BaseButton>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import { BaseAlert, BaseModal, BaseButton, ownValue } from '@autobot/ui'
import { ref, computed, watch } from 'vue'
import { displayNameOf } from '@/utils/displayName'
import { useI18n } from 'vue-i18n'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { useLatestRequest } from '@/composables/useLatestRequest'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const { t } = useI18n()
const { confirm } = useConfirmDialog()
const logger = createLogger('ShareKnowledgeDialog')

/**
 * Share Knowledge Dialog Component
 *
 * Issue #679: Dialog for sharing knowledge with users and groups.
 * Issue #2072: Replaced mock user search data with real API call.
 * Issue #3984: Fetch user/group names from API instead of displaying IDs.
 * Issue #22023: Mounted on the Manage entry dialog; the parent saves (`useKnowledgeShare`).
 */

// Types
interface ShareEntity {
  id: string
  name: string
  type: 'user' | 'group'
}

interface Props {
  isOpen: boolean
  factId: string
  factTitle: string
  currentUsers?: string[]
  currentGroups?: string[]
  /** Who can see the entry now, as the access route answers it. */
  visibility?: string
  /** The parent is writing the change to the server. */
  saving?: boolean
  /** The last write was refused or failed, so it may have been applied in part. */
  saveFailed?: boolean
  /** What the server holds could not be read; the lists are the last ones that were. */
  stateUnknown?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  currentUsers: () => [],
  currentGroups: () => [],
  visibility: 'private',
  saving: false,
  saveFailed: false,
  stateUnknown: false,
})

// Emits
const emit = defineEmits<{
  'close': []
  'save': [users: string[], groups: string[]]
}>()

// State
const searchQuery = ref('')
const searchResults = ref<ShareEntity[]>([])
const currentAccess = ref<ShareEntity[]>([])
const originalAccess = ref<ShareEntity[]>([])
const searching = ref(false)
const searchError = ref<string | null>(null)
const showNoResults = ref(false)

const searchInput = ref<HTMLInputElement | null>(null)
const names = useLatestRequest()

// Cache for user/group lookups to avoid repeated API calls
const entityCache = new Map<string, ShareEntity>()

// Computed
/** Only who is listed counts: a name that arrives later is no change. */
const listKey = (list: ShareEntity[]) => list.map((a) => `${a.type}:${a.id}`).sort().join()
const hasChanges = computed(() => listKey(currentAccess.value) !== listKey(originalAccess.value))
/** Equal lists say nothing when the server may hold something else: Save stays and closing asks. */
const unsettled = computed(() => hasChanges.value || props.saveFailed || props.stateUnknown)

// Naming someone changes nothing on a wider entry (`share_fact`, #24137).
const addable = computed(() => ['private', 'shared', 'group'].includes(props.visibility))
const SCOPE_LABELS: Record<string, string> = {
  private: 'knowledge.share.scope.private',
  shared: 'knowledge.share.scope.shared',
  group: 'knowledge.share.scope.group',
  organization: 'knowledge.share.scope.organization',
  system: 'knowledge.share.scope.system',
  public: 'knowledge.share.scope.system',
}
const scopeLabel = computed(() => ownValue(SCOPE_LABELS, props.visibility, 'knowledge.share.scope.private'))

// Methods
/** Names from the organisation search: reading one user by id is for that user or an admin only. */
const cacheOrganisationNames = async (): Promise<void> => {
  try {
    const response = (await apiClient.call('get', '/api/user-management/users/search', {
      query: { q: '', limit: 50 },
    })) as { users?: ShareEntity[] }
    for (const user of response?.users ?? []) entityCache.set(`user:${user.id}`, user)
  } catch (err) {
    logger.warn('Failed to list organisation users: %o', err)
  }
}

const fetchEntityName = async (id: string, type: 'user' | 'group'): Promise<string> => {
  const cacheKey = `${type}:${id}`

  // Check cache first
  if (entityCache.has(cacheKey)) {
    return entityCache.get(cacheKey)?.name || id
  }

  try {
    let displayName = id
    if (type === 'user') {
      const userData = await apiClient.call('get', '/api/user-management/users/{user_id}', { path: { user_id: id } })
      if (userData) {
        // #14939: the shared ladder -- no email rung, which put addresses where names go.
        displayName = displayNameOf(userData, id)
      }
    } else {
      const groupData = await apiClient.call('get', '/api/user-management/teams/{team_id}', { path: { team_id: id } })
      if (groupData) {
        displayName = groupData.name || id
      }
    }

    // Cache the result
    entityCache.set(cacheKey, { id, name: displayName, type })
    return displayName
  } catch (err) {
    logger.warn(`Failed to fetch ${type} details for ${id}: %o`, err)
    return id
  }
}

const listed = (ids: string[], type: ShareEntity['type']): ShareEntity[] =>
  ids.map((id) => ({ id, type, name: entityCache.get(`${type}:${id}`)?.name ?? id }))

/** Names only: the lists are already there, and a newer opening drops these results. */
const resolveNames = async (mine: number) => {
  if (props.currentUsers.length > 0) await cacheOrganisationNames()
  for (const { id, type } of [...originalAccess.value]) {
    const name = await fetchEntityName(id, type)
    if (!names.isCurrent(mine)) return
    for (const entry of currentAccess.value) {
      if (entry.id === id && entry.type === type) entry.name = name
    }
  }
}

// The lists are filled from the ids at once: a save before the names arrive must not read as "remove everyone".
const initializeAccessList = () => {
  const list = [...listed(props.currentUsers, 'user'), ...listed(props.currentGroups, 'group')]
  currentAccess.value = list
  originalAccess.value = list.map((entry) => ({ ...entry }))
  searchQuery.value = ''
  searchResults.value = []
  searchError.value = null
  showNoResults.value = false
  void resolveNames(names.begin())
}

// Declared AFTER initializeAccessList: `immediate` runs the callback during setup, and a dialog mounted
// open used to reach the const before its initialisation (ReferenceError, #18694).
watch(
  () => [props.currentUsers, props.currentGroups, props.isOpen],
  () => {
    if (props.isOpen) {
      initializeAccessList()
    }
  },
  { immediate: true }
)

const handleSearch = async () => {
  const query = searchQuery.value
  if (query.length < 2) {
    searchResults.value = []
    searchError.value = null
    showNoResults.value = false
    return
  }

  searching.value = true
  searchError.value = null
  showNoResults.value = false
  searchResults.value = []

  try {
    const response = (await apiClient.call('get', '/api/user-management/users/search', {
      query: { q: query, limit: 10 },
    })) as { users: ShareEntity[]; available: boolean; message?: string }

    if (!response.available) {
      searchError.value = t('knowledge.share.searchUnavailable')
      logger.debug('User search not available: %s', response.message)
      return
    }

    searchResults.value = response.users
    showNoResults.value = response.users.length === 0
  } catch (err) {
    logger.error('User search failed: %o', err)
    searchError.value = t('knowledge.share.searchError')
  } finally {
    searching.value = false
  }
}

const addEntity = (entity: ShareEntity) => {
  // Check if already in list
  const exists = currentAccess.value.some(
    (a) => a.id === entity.id && a.type === entity.type
  )

  if (!exists) {
    currentAccess.value.push({ ...entity })
  }

  // Clear search
  searchQuery.value = ''
  searchResults.value = []
  searchError.value = null
  showNoResults.value = false
  searchInput.value?.focus()
}

const removeEntity = (entity: ShareEntity) => {
  currentAccess.value = currentAccess.value.filter(
    (a) => !(a.id === entity.id && a.type === entity.type)
  )
  searchInput.value?.focus()
}

const saveChanges = () => {
  const idsOf = (type: ShareEntity['type']) => currentAccess.value.filter((a) => a.type === type).map((a) => a.id)
  emit('save', idsOf('user'), idsOf('group'))
}

const closeDialog = async () => {
  if (unsettled.value) {
    if (!(await confirm({ title: t('common.confirm'), message: t('knowledge.share.unsavedConfirm') }))) {
      return
    }
  }
  emit('close')
}
</script>

<style scoped>
.modal-title-inner {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.search-section {
  margin-bottom: var(--spacing-6);
}

.search-section label {
  display: block;
  margin-bottom: var(--spacing-2);
  font-weight: 500;
  color: var(--text-secondary);
}

.search-input-wrapper {
  position: relative;
}

.search-icon {
  position: absolute;
  left: 0.75rem;
  top: 50%;
  transform: translateY(-50%);
  color: var(--text-muted);
}

.search-input {
  width: 100%;
  padding: var(--spacing-2) var(--spacing-3) var(--spacing-2) var(--spacing-10);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  font-size: var(--text-sm);
  background-color: var(--bg-secondary);
  color: var(--text-primary);
}

.search-input:focus {
  outline: none;
  border-color: var(--color-electric-500);
  box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.1);
}
.search-input:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

.search-results {
  margin-bottom: var(--spacing-6);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  max-height: 200px;
  overflow-y: auto;
}

.search-status {
  padding: var(--spacing-3);
  text-align: center;
  color: var(--text-muted);
  font-size: var(--text-sm);
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-2);
}

.search-status--error {
  color: var(--alert-text);
}

.search-result-item {
  padding: var(--spacing-3);
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  cursor: pointer;
  transition: background-color var(--duration-200);
}

.search-result-item:hover {
  background-color: var(--bg-secondary);
}

.search-result-item .icon {
  color: var(--text-muted);
}

.result-name {
  flex: 1;
  font-weight: 500;
  color: var(--text-primary);
}

.result-type {
  font-size: var(--text-xs);
  color: var(--text-muted);
  text-transform: uppercase;
}

.current-access h4 {
  margin: var(--spacing-0) var(--spacing-0) var(--spacing-4) var(--spacing-0);
  font-size: var(--text-base);
  font-weight: 600;
  color: var(--text-primary);
}

.empty-state {
  padding: var(--spacing-8);
  text-align: center;
  color: var(--text-muted);
  font-style: italic;
}

.access-list {
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
}

.access-item {
  padding: var(--spacing-3);
  display: flex;
  justify-content: space-between;
  align-items: center;
  border-bottom: 1px solid var(--border-default);
}

.access-item:last-child {
  border-bottom: none;
}

.access-info {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  flex: 1;
}

.access-info .icon {
  color: var(--text-muted);
}

.access-name {
  font-weight: 500;
  color: var(--text-primary);
}

.access-type {
  font-size: var(--text-xs);
  color: var(--text-muted);
  text-transform: uppercase;
}

.access-controls {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.remove-button {
  background: none;
  border: none;
  padding: var(--spacing-2);
  cursor: pointer;
  color: var(--alert-text);
  border-radius: var(--radius-default);
  transition: background-color var(--duration-200);
}

.remove-button:hover {
  background-color: var(--color-error-bg);
}
</style>
