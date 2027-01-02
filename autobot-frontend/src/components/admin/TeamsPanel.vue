<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- TeamsPanel (#22216): the teams of the chosen organization on the left, the members of the chosen team on the right. -->
<template>
  <div class="flex flex-col gap-4" data-testid="teams">
    <BaseAlert v-if="choicesFailed" variant="error" :message="t(`${NS}.organizationsFailed`)" data-testid="team-organizations-failed" />
    <EmptyState v-else-if="organizations && !organizations.length" :title="t(`${NS}.noOrganizations`)" />
    <template v-else-if="organization">
      <div class="flex flex-wrap items-center gap-3">
        <span class="text-sm font-medium" aria-hidden="true">{{ t(`${NS}.organization`) }}</span>
        <BaseSelectMenu v-model="organization" :options="organizationOptions" :label="t(`${NS}.organization`)" />
      </div>
      <div class="grid items-start gap-4 lg:grid-cols-2">
        <BaseCard flush :title="t(`${NS}.title`)" :subtitle="t(`${NS}.subtitle`)">
          <template #actions>
            <BaseButton size="sm" data-testid="team-new" @click="formOpen = true">{{ t(`${NS}.new`) }}</BaseButton>
            <BaseButton size="sm" variant="secondary" :disabled="loading" @click="refresh">{{ t('common.refresh') }}</BaseButton>
          </template>
          <div class="p-4">
            <BaseInput v-model="search" type="search" :aria-label="t(`${NS}.search`)" :placeholder="t(`${NS}.search`)" />
          </div>
          <BaseAlert v-if="loadFailed" class="m-4" variant="error" :message="t(`${NS}.loadFailed`)" data-testid="teams-failed" />
          <BaseTable
            v-if="!loadFailed || teams?.length"
            :columns="columns"
            :rows="teams ?? []"
            :loading="loading && !teams"
            :loading-label="t('common.loading')"
            :aria-label="t(`${NS}.title`)"
            :empty-title="t(`${NS}.empty`)"
          >
            <template #cell-name="{ row }">
              <BaseButton size="sm" variant="ghost" :aria-pressed="row.id === chosen?.id" @click="chosen = row as Team">
                {{ row.name }}
              </BaseButton>
              <BaseBadge v-if="row.is_default" size="sm" variant="neutral">{{ t(`${NS}.default`) }}</BaseBadge>
            </template>
          </BaseTable>
          <BasePagination
            v-if="pages > 1"
            v-model:page="page"
            class="p-4"
            :total-pages="pages"
            :disabled="loading"
            :labels="{ previous: t('common.previous'), next: t('common.next') }"
            :label="t(`${NS}.pages`)"
          />
        </BaseCard>
        <TeamMembersCard v-if="chosen" ref="card" :organization-id="organization" :team="chosen" @changed="reload" />
        <EmptyState v-else :title="t(`${NS}.chooseTeam`)" />
      </div>
      <TeamFormDialog :open="formOpen" :organization-id="organization" @close="formOpen = false" @saved="saved" />
    </template>
    <p v-else role="status" class="m-0 text-sm text-autobot-text-secondary">{{ t('common.loading') }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  BaseAlert, BaseBadge, BaseButton, BaseCard, BaseInput, BasePagination, BaseSelectMenu, BaseTable, EmptyState,
} from '@autobot/ui'
import TeamFormDialog from '@/components/admin/TeamFormDialog.vue'
import TeamMembersCard from '@/components/admin/TeamMembersCard.vue'
import { useDebounce } from '@/composables/useDebounce'
import { organizationsApi, type Organization } from '@/composables/useOrganizationsAdmin'
import { TEAMS_PER_PAGE, useTeamsAdmin, type Team } from '@/composables/useTeamsAdmin'
import { createLogger } from '@/utils/debugUtils'

const NS = 'adminUsers.teams'
const SEARCH_DELAY_MS = 300
const { t } = useI18n()
const logger = createLogger('TeamsPanel')
const { teams, total, page, search, loading, loadFailed, load } = useTeamsAdmin()

/** null until the organizations were read. */
const organizations = ref<Organization[] | null>(null)
const choicesFailed = ref(false)
const organization = ref('')
const organizationOptions = computed(() => (organizations.value ?? []).map(({ id, name }) => ({ value: id, label: name })))

const columns = computed(() => [
  { key: 'name', label: t(`${NS}.team`) },
  { key: 'description', label: t(`${NS}.description`), wrap: true },
  { key: 'member_count', label: t(`${NS}.members`), numeric: true },
])
const pages = computed(() => Math.ceil(total.value / TEAMS_PER_PAGE))
/** Stays chosen while the list is searched or paged. */
const chosen = ref<Team | null>(null)
watch(teams, (found) => {
  chosen.value = found?.find((team) => team.id === chosen.value?.id) ?? chosen.value
})
const formOpen = ref(false)

const reload = (): Promise<void> => load(organization.value)

const card = ref<InstanceType<typeof TeamMembersCard> | null>(null)

/** The list of teams, and the members of the chosen one. */
function refresh(): void {
  void reload()
  void card.value?.reload()
}

function toFirstPage(): void {
  if (page.value === 1) void reload()
  else page.value = 1
}

watch(organization, () => {
  teams.value = null
  chosen.value = null
  toFirstPage()
})
watch(useDebounce(search, SEARCH_DELAY_MS), toFirstPage)
watch(page, () => void reload())

function saved(): void {
  formOpen.value = false
  void reload()
}

onMounted(async () => {
  try {
    organizations.value = await organizationsApi.choices()
    organization.value = organizations.value[0]?.id ?? ''
  } catch (err) {
    logger.error('Could not list the organizations', err)
    choicesFailed.value = true
  }
})
</script>
