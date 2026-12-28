<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- TeamMembersCard (#22216): the members of one team, their roles, and adding or removing a person. -->
<template>
  <BaseCard flush :title="team.name" :subtitle="team.description ?? undefined" data-testid="team-members">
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
        <strong class="font-medium">{{ row.display_name || row.username }}</strong>
        <span class="block text-xs text-autobot-text-secondary">{{ row.email }}</span>
      </template>
      <template #cell-role="{ row }">
        <!-- Controlled: after a failed change the list is read again and the menu shows the stored role. -->
        <BaseSelectMenu
          size="sm"
          :model-value="String(row.role)"
          :options="roleOptions"
          :label="t(`${NS}.roleOf`, { name: row.username })"
          :disabled="busy || isOnlyOwner(row as TeamMember)"
          @update:model-value="(role) => changeRole(row as TeamMember, role as TeamRole)"
        />
      </template>
      <template #actions="{ row }">
        <BaseButton
          size="sm"
          variant="error"
          :disabled="busy || isOnlyOwner(row as TeamMember)"
          :aria-label="t(`${NS}.removeNamed`, { name: row.username })"
          @click="remove(row as TeamMember)"
        >
          {{ t('common.remove') }}
        </BaseButton>
      </template>
    </BaseTable>
    <p v-if="owners === 1" class="m-0 px-4 pt-3 text-xs text-autobot-text-tertiary">{{ t(`${NS}.oneOwner`) }}</p>

    <form class="flex flex-wrap items-end gap-3 p-4" data-testid="team-member-add" @submit.prevent="add">
      <BaseInput v-model="search" type="search" class="min-w-48 flex-1" :label="t(`${NS}.findPerson`)" />
      <BaseSelectMenu
        v-model="person"
        :options="people"
        :label="t(`${NS}.person`)"
        :placeholder="t(people.length ? `${NS}.choosePerson` : `${NS}.nobodyFound`)"
        :disabled="busy || !people.length"
      />
      <BaseSelectMenu v-model="newRole" :options="roleOptions" :label="t(`${NS}.newRole`)" :disabled="busy" />
      <BaseButton type="submit" :disabled="busy || !person">{{ t(`${NS}.addMember`) }}</BaseButton>
    </form>
    <p v-if="searchFailed" class="m-0 px-4 pb-4 text-sm text-autobot-error" role="alert">{{ t(`${NS}.searchFailed`) }}</p>
  </BaseCard>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  BaseAlert, BaseButton, BaseCard, BaseInput, BaseSelectMenu, BaseTable, createDateFormatter, httpErrorText, isHttpError,
} from '@autobot/ui'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { useDebounce } from '@/composables/useDebounce'
import { useLatestRequest } from '@/composables/useLatestRequest'
import { TEAM_ROLES, teamsApi, type Team, type TeamCandidate, type TeamMember, type TeamRole } from '@/composables/useTeamsAdmin'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{ organizationId: string; team: Team }>()
/** The number of members may have changed. */
const emit = defineEmits<{ changed: [] }>()

const NS = 'adminUsers.teams'
const SEARCH_DELAY_MS = 300
const { t } = useI18n()
const logger = createLogger('TeamMembersCard')
const { confirm } = useConfirmDialog()
const formatDate = createDateFormatter()

/** null until the members were read. */
const members = ref<TeamMember[] | null>(null)
const loading = ref(false)
const loadFailed = ref(false)
const busy = ref(false)
const failure = ref('')
const membersRequest = useLatestRequest()

const columns = computed(() => [
  { key: 'username', label: t(`${NS}.member`) },
  { key: 'role', label: t('adminUsers.colRole') },
  { key: 'joined_at', label: t(`${NS}.joinedAt`), formatter: (value: unknown) => formatDate(value as string) },
])
const roleOptions = computed(() => TEAM_ROLES.map((role) => ({ value: role, label: t(`${NS}.roles.${role}`) })))
const owners = computed(() => members.value?.filter((member) => member.role === 'owner').length ?? 0)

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
  const inTeam = new Set(members.value?.map((member) => member.user_id))
  return candidates.value.filter((found) => !inTeam.has(found.id)).map((found) => ({ value: found.id, label: found.name }))
})

async function findPeople(): Promise<void> {
  const token = searchRequest.begin()
  searchFailed.value = false
  person.value = ''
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

watch(() => [props.organizationId, props.team.id], () => {
  members.value = null
  failure.value = ''
  void load()
}, { immediate: true })
watch([() => props.organizationId, settledSearch], () => void findPeople(), { immediate: true })

/** One change to the members; the list is read again also after a failure. */
async function run(change: () => Promise<unknown>, failed: string): Promise<void> {
  const team = props.team.id
  busy.value = true
  failure.value = ''
  let text = ''
  try {
    await change()
  } catch (err) {
    logger.error('Could not change the members', err)
    text = isHttpError(err) && err.status === 400 ? t(`${NS}.ownerNeeded`) : httpErrorText(err, failed)
  } finally {
    busy.value = false
  }
  emit('changed')
  if (props.team.id !== team) return
  failure.value = text
  await load()
}

function changeRole(member: TeamMember, role: TeamRole): Promise<void> {
  const name = member.username
  return run(() => teamsApi.changeRole(props.organizationId, props.team.id, member.user_id, role), t(`${NS}.roleFailed`, { name }))
}

async function remove(member: TeamMember): Promise<void> {
  const name = member.username
  const { organizationId, team } = props
  if (!(await confirm({ title: t(`${NS}.removeTitle`), message: t(`${NS}.removeConfirm`, { name, team: team.name }) }))) return
  await run(() => teamsApi.removeMember(organizationId, team.id, member.user_id), t(`${NS}.removeFailed`, { name }))
}

async function add(): Promise<void> {
  const chosen = person.value
  if (busy.value || !chosen) return
  await run(
    () => teamsApi.addMember(props.organizationId, props.team.id, chosen, newRole.value as TeamRole),
    t(`${NS}.addFailed`),
  )
  if (!failure.value) person.value = ''
}
</script>
