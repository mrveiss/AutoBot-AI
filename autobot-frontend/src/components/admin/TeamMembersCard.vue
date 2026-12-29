<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- TeamMembersCard (#22216): the members of one team, their roles, and adding or removing a person. -->
<template>
  <BaseCard flush :title="team.name" :subtitle="team.description ?? undefined" data-testid="team-members">
    <p class="sr-only" role="status" data-testid="team-member-done">{{ done }}</p>
    <BaseAlert v-if="failure" class="m-4" variant="error" :message="failure" data-testid="team-member-failed" />
    <BaseAlert v-if="loadFailed" class="m-4" variant="error" :message="t(`${NS}.membersFailed`)" data-testid="team-members-failed" />
    <BaseTable
      v-if="!loadFailed || members"
      row-key="user_id"
      :columns="columns"
      :rows="members ?? []"
      :loading="loading && !members"
      :loading-label="t('common.loading')"
      :aria-label="t(`${NS}.membersOf`, { name: team.name })"
      :empty-title="t(`${NS}.noMembers`)"
      :actions-label="t('common.actions')"
    >
      <template #cell-username="{ row }">
        <strong class="font-medium">{{ nameOf(row as TeamMember) }}</strong>
        <span class="block text-xs text-autobot-text-secondary">{{ row.email }}</span>
      </template>
      <template #cell-role="{ row }">
        <!-- Controlled: after a failed change the list is read again and the menu shows the stored role. -->
        <BaseSelectMenu
          size="sm"
          :model-value="String(row.role)"
          :options="roleOptions"
          :label="t(`${NS}.roleOf`, { name: nameOf(row as TeamMember) })"
          :disabled="busy || isOnlyOwner(row as TeamMember)"
          @update:model-value="(role) => changeRole(row as TeamMember, role as TeamRole)"
        />
      </template>
      <template #actions="{ row }">
        <BaseButton
          size="sm"
          variant="error"
          :disabled="busy || isOnlyOwner(row as TeamMember)"
          :aria-label="t(`${NS}.removeNamed`, { name: nameOf(row as TeamMember) })"
          :aria-describedby="isOnlyOwner(row as TeamMember) ? ownerNoteId : undefined"
          @click="remove(row as TeamMember)"
        >
          {{ t('common.remove') }}
        </BaseButton>
      </template>
    </BaseTable>
    <p v-if="owners === 1" :id="ownerNoteId" class="m-0 px-4 pt-3 text-xs text-autobot-text-tertiary">{{ t(`${NS}.oneOwner`) }}</p>

    <form class="flex flex-wrap items-end gap-3 p-4" data-testid="team-member-add" @submit.prevent="add">
      <BaseInput v-model="search" type="search" class="min-w-48 flex-1" :label="t(`${NS}.findPerson`)" />
      <div class="flex flex-col gap-1">
        <span class="text-sm font-medium" aria-hidden="true">{{ t(`${NS}.person`) }}</span>
        <BaseSelectMenu
          v-model="person"
          :options="people"
          :label="t(`${NS}.person`)"
          :placeholder="personPlaceholder"
          :disabled="busy || !people.length"
        />
      </div>
      <div class="flex flex-col gap-1">
        <span class="text-sm font-medium" aria-hidden="true">{{ t(`${NS}.newRole`) }}</span>
        <BaseSelectMenu v-model="newRole" :options="roleOptions" :label="t(`${NS}.newRole`)" :disabled="busy" />
      </div>
      <BaseButton type="submit" :disabled="busy || !person">{{ t(`${NS}.addMember`) }}</BaseButton>
    </form>
    <p v-if="searchFailed" class="m-0 px-4 pb-4 text-sm text-autobot-error" role="alert">{{ t(`${NS}.searchFailed`) }}</p>
  </BaseCard>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  BaseAlert, BaseButton, BaseCard, BaseInput, BaseSelectMenu, BaseTable, createDateFormatter, httpErrorText, isHttpError,
} from '@autobot/ui'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { useDebounce } from '@/composables/useDebounce'
import { useLatestRequest } from '@/composables/useLatestRequest'
import { useToast } from '@/composables/useToast'
import { MOST_CANDIDATES, TEAM_ROLES, teamsApi, type Team, type TeamCandidate, type TeamMember, type TeamRole } from '@/composables/useTeamsAdmin'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{ organizationId: string; team: Team }>()
/** The number of members may have changed. */
const emit = defineEmits<{ changed: [] }>()

const NS = 'adminUsers.teams'
const SEARCH_DELAY_MS = 300
const { t } = useI18n()
const logger = createLogger('TeamMembersCard')
const { confirm } = useConfirmDialog()
const { showToast } = useToast()
/** Set when another organization or tab is opened: what a late answer says must then be shown elsewhere. */
let gone = false
onBeforeUnmount(() => (gone = true))
const formatDate = createDateFormatter()

/** null until the members were read. */
const members = ref<TeamMember[] | null>(null)
const loading = ref(false)
const loadFailed = ref(false)
const busy = ref(false)
const failure = ref('')
const done = ref('')
const ownerNoteId = `${useId()}-only-owner`
const membersRequest = useLatestRequest()

const columns = computed(() => [
  { key: 'username', label: t(`${NS}.member`) },
  { key: 'role', label: t('adminUsers.colRole') },
  { key: 'joined_at', label: t(`${NS}.joinedAt`), formatter: (value: unknown) => formatDate(value as string) },
])
const roleOptions = computed(() => TEAM_ROLES.map((role) => ({ value: role, label: t(`${NS}.roles.${role}`) })))
const owners = computed(() => members.value?.filter((member) => member.role === 'owner').length ?? 0)

function nameOf(member: TeamMember): string {
  return member.display_name || member.username
}

/** The server refuses to leave a team without an owner. */
function isOnlyOwner(member: TeamMember): boolean {
  return member.role === 'owner' && owners.value === 1
}

async function load(): Promise<void> {
  const token = membersRequest.begin()
  loading.value = true
  loadFailed.value = false
  try {
    const found = await teamsApi.members(props.organizationId, props.team.id)
    if (membersRequest.isCurrent(token)) members.value = found
  } catch (err) {
    logger.error('Could not read the members', err)
    if (membersRequest.isCurrent(token)) loadFailed.value = true
  } finally {
    if (membersRequest.isCurrent(token)) loading.value = false
  }
}

// People of the organization who are not in the team yet.
const search = ref('')
const settledSearch = useDebounce(search, SEARCH_DELAY_MS)
const candidates = ref<TeamCandidate[]>([])
const searchFailed = ref(false)
const person = ref('')
const newRole = ref<string>('member')
const searchRequest = useLatestRequest()
const people = computed(() => {
  if (!members.value) return [] // who is in the team already is not known yet
  const inTeam = new Set(members.value.map((member) => member.user_id))
  return candidates.value.filter((found) => !inTeam.has(found.id)).map((found) => ({ value: found.id, label: found.name }))
})

// Said only when it is known: not while the members or the people are not read.
const nobodyLeft = computed(() => !!members.value && !searchFailed.value && !people.value.length)

// A full result may leave people out: they are found by typing a name.
const personPlaceholder = computed(() => {
  if (!nobodyLeft.value) return t(`${NS}.choosePerson`)
  return t(candidates.value.length >= MOST_CANDIDATES ? `${NS}.typeName` : `${NS}.nobodyFound`)
})

// Only somebody who is still offered stays chosen: not after joining the team, nor when another team is opened.
watch(people, (offered) => {
  if (!offered.some(({ value }) => value === person.value)) person.value = ''
})

async function findPeople(): Promise<void> {
  const token = searchRequest.begin()
  searchFailed.value = false
  try {
    const found = await teamsApi.candidates(props.organizationId, settledSearch.value.trim())
    if (searchRequest.isCurrent(token)) candidates.value = found
  } catch (err) {
    logger.error('Could not search for people', err)
    if (!searchRequest.isCurrent(token)) return
    candidates.value = []
    searchFailed.value = true
  }
}

watch([() => props.organizationId, () => props.team.id], () => {
  members.value = null
  failure.value = done.value = search.value = ''
  newRole.value = 'member'
  void load()
}, { immediate: true })
watch([() => props.organizationId, settledSearch], () => void findPeople(), { immediate: true })

/** The panel's Refresh reads this card again too, so that a failed read can be repeated. */
defineExpose({ reload: () => Promise.all([load(), findPeople()]) })

/** The server's own words for these are only "Conflict" and the like. */
function refusal(err: unknown, failed: string): string {
  if (isHttpError(err) && err.status === 400) return t(`${NS}.ownerNeeded`)
  if (isHttpError(err) && err.status === 404) return t(`${NS}.gone`)
  if (isHttpError(err) && err.status === 409) return t(`${NS}.alreadyMember`)
  return httpErrorText(err, failed)
}

/** One change to the members; the list is read again also after a failure. */
async function run(change: () => Promise<unknown>, succeeded: string, failed: string): Promise<void> {
  const { id, name } = props.team
  busy.value = true
  failure.value = done.value = ''
  let text = ''
  try {
    await change()
  } catch (err) {
    logger.error('Could not change the members', err)
    text = refusal(err, failed)
  } finally {
    busy.value = false
  }
  if (gone) {
    if (text) showToast(`${name}: ${text}`, 'error')
    return
  }
  emit('changed')
  if (props.team.id !== id) {
    failure.value = text && `${name}: ${text}` // another team is shown by now
    return
  }
  failure.value = text
  if (!text) done.value = succeeded
  await load()
}

function changeRole(member: TeamMember, role: TeamRole): Promise<void> {
  const name = nameOf(member)
  return run(
    () => teamsApi.changeRole(props.organizationId, props.team.id, member.user_id, role),
    t(`${NS}.roleChanged`, { name }),
    t(`${NS}.roleFailed`, { name }),
  )
}

async function remove(member: TeamMember): Promise<void> {
  const name = nameOf(member)
  const { organizationId, team } = props
  if (!(await confirm({ title: t(`${NS}.removeTitle`), message: t(`${NS}.removeConfirm`, { name, team: team.name }) }))) return
  await run(
    () => teamsApi.removeMember(organizationId, team.id, member.user_id),
    t(`${NS}.removed`, { name }),
    t(`${NS}.removeFailed`, { name }),
  )
}

async function add(): Promise<void> {
  const chosen = person.value
  if (busy.value || !chosen) return
  await run(
    () => teamsApi.addMember(props.organizationId, props.team.id, chosen, newRole.value as TeamRole),
    t(`${NS}.added`),
    t(`${NS}.addFailed`),
  )
}
</script>
