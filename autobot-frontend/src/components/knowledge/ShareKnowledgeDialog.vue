<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ShareKnowledgeDialog — who a knowledge entry is shared with (#679, #18906). Each add and remove
  is sent at once. People are found by search; the teams offered are the person's own. Only the
  names the visibility puts in force are listed (#24137), and nothing can be added where the server
  would store a name that changes nothing: its audience already reads it, or its visibility has no shares.
-->
<template>
  <BaseModal
    :close-label="t('ui.modal.closeDialog')"
    :model-value="isOpen"
    :title="t('knowledge.share.title', { name: factTitle })"
    size="md"
    scrollable
    @close="emit('close')"
  >
    <div class="flex flex-col gap-4">
      <BaseAlert v-if="failure" variant="error">{{ failure }}</BaseAlert>

      <template v-if="canAdd">
        <BaseInput
          :model-value="searchQuery"
          :label="t('knowledge.share.shareWith')"
          :placeholder="t('knowledge.share.searchPlaceholder')"
          @update:model-value="search"
        />

        <BaseAlert v-if="searchError" variant="error">{{ searchError }}</BaseAlert>
        <div role="status" class="text-sm text-[var(--muted)]">
          <p v-if="searching" class="m-0">{{ t('knowledge.share.searching') }}</p>
          <template v-else-if="searched">
            <p v-if="capped" class="m-0">{{ t('knowledge.share.moreResults', { count: USER_SEARCH_LIMIT }) }}</p>
            <p v-else-if="candidates.length === 0" class="m-0">{{ t('knowledge.share.noResults') }}</p>
            <span v-if="candidates.length" class="sr-only">
              {{ t('knowledge.share.resultCount', { count: candidates.length }) }}
            </span>
          </template>
        </div>
        <ul v-if="candidates.length" class="m-0 flex list-none flex-col gap-1 p-0">
          <li v-for="user in candidates" :key="user.id">
            <BaseButton variant="ghost" size="sm" :disabled="loading" data-testid="share-add" @click="add(user.id)">
              <Icon name="user" aria-hidden="true" />{{ user.name }}
            </BaseButton>
          </li>
        </ul>

        <section v-if="teamCandidates.length">
          <h4 class="mb-2 mt-0 text-[var(--text)]">{{ t('knowledge.share.yourTeams') }}</h4>
          <ul class="m-0 flex list-none flex-col gap-1 p-0">
            <li v-for="team in teamCandidates" :key="team.id">
              <BaseButton variant="ghost" size="sm" :disabled="loading" data-testid="share-add-team" @click="addTeam(team.id)">
                <Icon name="users" aria-hidden="true" />{{ team.name }}
              </BaseButton>
            </li>
          </ul>
        </section>
      </template>

      <section>
        <h4 class="mb-2 mt-0 text-[var(--text)]">{{ t('knowledge.share.currentAccess') }}</h4>
        <p v-if="audience" class="m-0 text-sm text-[var(--muted)]" data-testid="share-audience">{{ audience }}</p>
        <ul v-if="shares.length" class="m-0 flex list-none flex-col gap-1 p-0">
          <li v-for="share in shares" :key="`${share.type}-${share.id}`" class="flex items-center gap-2 text-[var(--text)]">
            <Icon :name="share.type === 'user' ? 'user' : 'users'" aria-hidden="true" />
            <span class="flex-1">{{ share.name }}</span>
            <span class="text-xs text-[var(--muted)]">
              {{ share.type === 'user' ? t('knowledge.share.user') : t('knowledge.share.team') }}
            </span>
            <BaseButton
              variant="ghost"
              size="sm"
              :disabled="loading"
              :aria-label="t('knowledge.share.removeAccess', { name: share.name })"
              data-testid="share-remove"
              @click="remove(share)"
            >
              <Icon name="trash-alt" aria-hidden="true" />
            </BaseButton>
          </li>
        </ul>
      </section>
    </div>
  </BaseModal>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseInput, BaseModal, isHttpError } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { useKnowledgeCollaboration } from '@/composables/useKnowledgeCollaboration'
import type { AccessInfo } from '@/composables/useKnowledgeCollaboration'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

interface Named {
  id: string
  name: string
}
type Share = Named & { type: 'user' | 'group' }

/** The server-side cap on one user search. */
const USER_SEARCH_LIMIT = 50
/** Access levels the server's read check grants to every signed-in user, whatever the visibility. */
const OPEN_ACCESS_LEVELS = ['general', 'autobot']

const props = defineProps<{ isOpen: boolean; factId: string; factTitle: string }>()
const emit = defineEmits<{ close: [] }>()

const { t } = useI18n()
const logger = createLogger('ShareKnowledgeDialog')
const { shareKnowledge, unshareKnowledge, getAccessInfo, loading, error } = useKnowledgeCollaboration()

const access = ref<AccessInfo | null>(null)
const names = ref<Record<string, string>>({})
const searchQuery = ref('')
const found = ref<Named[]>([])
const searching = ref(false)
const searchError = ref<string | null>(null)
const searched = ref(false)
const capped = ref(false)
const myTeams = ref<Named[]>([])
const failure = ref<string | null>(null)

// The server's rule (#24137): `shared` reads both lists, `group` the teams only, any other
// visibility neither. A stored name outside that, or on an entry everyone reads, decides nothing.
const openToAll = computed(
  () =>
    OPEN_ACCESS_LEVELS.includes(access.value?.access_level ?? '') ||
    ['public', 'system'].includes(access.value?.visibility ?? ''),
)
function inForce(ids: 'shared_with' | 'group_ids', visibilities: string[]): string[] {
  return access.value && !openToAll.value && visibilities.includes(access.value.visibility) ? access.value[ids] : []
}
const peopleInForce = computed(() => inForce('shared_with', ['shared']))
const teamsInForce = computed(() => inForce('group_ids', ['shared', 'group']))

const shares = computed<Share[]>(() => {
  const named = (type: Share['type']) => (id: string) => ({ id, type, name: Object.hasOwn(names.value, id) ? names.value[id] : id })
  return [
    ...peopleInForce.value.map(named('user')),
    ...teamsInForce.value.map(named('group')),
  ]
})
const candidates = computed(() =>
  found.value.filter((user) => user.id !== access.value?.owner_id && !peopleInForce.value.includes(user.id)),
)

const teamCandidates = computed(() =>
  myTeams.value.filter((team) => !teamsInForce.value.includes(team.id)),
)
const canAdd = computed(
  () => !!access.value && !openToAll.value && ['private', 'group', 'shared'].includes(access.value.visibility),
)
/** Who reads the entry beyond the shares listed below it, or that nobody else does. */
const audience = computed(() => {
  const visibility = access.value?.visibility
  if (!visibility) return null
  if (openToAll.value) return t('knowledge.share.everyoneReads')
  if (visibility === 'organization') return t('knowledge.share.organisationReads')
  return shares.value.length ? null : t('knowledge.share.noAccess')
})

/** The user search answers 400 to a caller who belongs to no organisation. */
function searchFailure(err: unknown): string {
  const noOrganisation = isHttpError(err) && err.status === 400
  return t(noOrganisation ? 'knowledge.share.noOrganisation' : 'knowledge.share.searchError')
}

async function searchUsers(query: string) {
  return (await apiClient.call('get', '/api/user-management/users/search', {
    query: { q: query, limit: USER_SEARCH_LIMIT },
  })) as { users: Named[]; available: boolean; message?: string }
}

function remember(entries: Named[]): void {
  for (const entry of entries) names.value[entry.id] = entry.name
}

// Names come from the two lists an ordinary user may read: the organisation's users and their
// own teams. An id that is in neither stays on screen as the id.
async function loadNames(): Promise<void> {
  const [users, teams] = await Promise.allSettled([
    searchUsers(''),
    apiClient.call('get', '/api/user-management/teams/my-teams'),
  ])
  if (users.status === 'fulfilled') remember(users.value.users)
  else {
    logger.warn('User names could not be read: %o', users.reason)
    if (!searchQuery.value) searchError.value = searchFailure(users.reason)
  }
  if (teams.status === 'fulfilled') {
    myTeams.value = teams.value as Named[]
    remember(myTeams.value)
  } else logger.warn('Teams could not be read: %o', teams.reason)
}

/**
 * Make one change, if any, then read the access again. The list is read after a refusal too: the
 * server may have saved the change, or somebody else may have changed the entry. The composable
 * holds the translated message of a failure.
 */
async function attempt(change?: () => Promise<unknown>): Promise<void> {
  failure.value = null
  let refusal: string | null = null
  try {
    await change?.()
  } catch (err) {
    logger.warn('Sharing request failed: %o', err)
    // A team outside the caller's organisation, or a caller without one, is refused as not found.
    const noTeam = isHttpError(err) && err.status === 404 && err.detail === 'Team not found'
    refusal = noTeam ? t('knowledge.share.teamNotFound') : error.value
  }
  try {
    access.value = await getAccessInfo(props.factId)
  } catch (err) {
    logger.warn('Access information could not be read: %o', err)
    access.value = null // the list shown before may no longer be the access there is
    refusal ??= error.value
  }
  failure.value = refusal
}

const add = (userId: string) => attempt(() => shareKnowledge(props.factId, { user_ids: [userId] }))
const addTeam = (teamId: string) => attempt(() => shareKnowledge(props.factId, { group_ids: [teamId] }))
const remove = (share: Share) => attempt(() => unshareKnowledge(props.factId, share.id, share.type))

async function search(query: string): Promise<void> {
  searchQuery.value = query
  found.value = []
  searchError.value = null
  searched.value = false
  capped.value = false
  searching.value = query.length >= 2
  if (!searching.value) return
  try {
    const response = await searchUsers(query)
    if (query !== searchQuery.value) return
    // The server's own message is not translated, so it is not shown.
    if (!response.available) searchError.value = t('knowledge.share.searchUnavailable')
    else {
      found.value = response.users
      searched.value = true
      // The route returns no total: a full page means there may be more.
      capped.value = response.users.length >= USER_SEARCH_LIMIT
      remember(response.users)
    }
  } catch (err) {
    if (query !== searchQuery.value) return
    logger.error('User search failed: %o', err)
    searchError.value = searchFailure(err)
  }
  searching.value = false
}

// `immediate`: the dialog is mounted already open.
watch(
  () => props.factId,
  () => {
    void attempt()
    void loadNames()
  },
  { immediate: true },
)
</script>
