<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- OrganizationsPanel (#22216): the organizations, their use, and what a platform admin can change about them. -->
<template>
  <BaseCard flush :title="t(`${NS}.title`)" :subtitle="t(`${NS}.subtitle`)" data-testid="organizations">
    <template #actions>
      <BaseButton size="sm" data-testid="organization-new" @click="edit(null)">{{ t(`${NS}.new`) }}</BaseButton>
      <BaseButton size="sm" variant="secondary" :disabled="loading" @click="load">{{ t('common.refresh') }}</BaseButton>
    </template>

    <BaseAlert v-if="failure" class="m-4" variant="error" :message="failure" data-testid="organization-failed" />
    <div class="flex flex-wrap items-center gap-4 p-4">
      <BaseInput v-model="search" type="search" class="min-w-64 flex-1" :aria-label="t(`${NS}.search`)" :placeholder="t(`${NS}.search`)" />
      <BaseCheckbox v-model="includeInactive" name="include-inactive">{{ t(`${NS}.showInactive`) }}</BaseCheckbox>
    </div>
    <BaseAlert v-if="loadFailed" class="m-4" variant="error" :message="t(`${NS}.loadFailed`)" data-testid="organizations-failed" />
    <BaseTable
      v-if="!loadFailed || organizations?.length"
      :columns="columns"
      :rows="organizations ?? []"
      :loading="loading && !organizations"
      :loading-label="t('common.loading')"
      :aria-label="t(`${NS}.title`)"
      :empty-title="t(`${NS}.empty`)"
      :actions-label="t('common.actions')"
      :expanded-keys="expanded ? [expanded] : []"
      :detail-label="(row) => t(`${NS}.showUse`, { name: row.name })"
      @toggle-detail="(key) => toggleUse(String(key))"
    >
      <template #cell-name="{ row }">
        <strong class="font-medium">{{ row.name }}</strong>
        <span class="block font-mono text-xs text-autobot-text-tertiary">{{ row.slug }}</span>
        <span v-if="row.description" class="block text-xs text-autobot-text-secondary">{{ row.description }}</span>
      </template>
      <template #cell-is_active="{ row }">
        <BaseBadge size="sm" :variant="row.is_active ? 'success' : 'neutral'">
          {{ t(row.is_active ? 'adminUsers.statusActive' : 'adminUsers.statusInactive') }}
        </BaseBadge>
      </template>
      <template #detail>
        <p v-if="useFailed" class="m-0 text-sm text-autobot-error" role="alert">{{ t(`${NS}.useFailed`) }}</p>
        <p v-else-if="!use" class="m-0 text-sm text-autobot-text-secondary" role="status">{{ t('common.loading') }}</p>
        <dl v-else class="m-0 flex flex-wrap gap-8 text-sm" data-testid="organization-use">
          <div>
            <dt class="text-autobot-text-tertiary">{{ t(`${NS}.activeUsers`) }}</dt>
            <dd class="m-0">{{ use.users.current }}</dd>
          </div>
          <div>
            <dt class="text-autobot-text-tertiary">{{ t(`${NS}.teams`) }}</dt>
            <dd class="m-0">{{ use.teams.current }}</dd>
          </div>
          <div>
            <dt class="text-autobot-text-tertiary">{{ t(`${NS}.canAddUsers`) }}</dt>
            <dd class="m-0">{{ t(use.users.can_add ? 'common.yes' : 'common.no') }}</dd>
          </div>
        </dl>
      </template>
      <template #actions="{ row }">
        <span class="flex justify-end gap-2">
          <BaseButton size="sm" variant="secondary" :aria-label="t(`${NS}.editNamed`, { name: row.name })" @click="edit(String(row.id))">
            {{ t('common.edit') }}
          </BaseButton>
          <BaseButton
            v-if="row.is_active"
            size="sm"
            variant="secondary"
            :disabled="busy"
            :aria-label="t(`${NS}.deactivateNamed`, { name: row.name })"
            @click="change('deactivate', row as Organization)"
          >
            {{ t('adminUsers.titleDeactivate') }}
          </BaseButton>
          <BaseButton
            size="sm"
            variant="error"
            :disabled="busy"
            :aria-label="t(`${NS}.removeNamed`, { name: row.name })"
            @click="change('remove', row as Organization)"
          >
            {{ t('common.delete') }}
          </BaseButton>
        </span>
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

    <OrganizationFormDialog :open="formOpen" :organization-id="editing" @close="formOpen = false" @saved="saved" />
  </BaseCard>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  BaseAlert, BaseBadge, BaseButton, BaseCard, BaseCheckbox, BaseInput, BasePagination, BaseTable, createDateFormatter, httpErrorText,
} from '@autobot/ui'
import OrganizationFormDialog from '@/components/admin/OrganizationFormDialog.vue'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { useDebounce } from '@/composables/useDebounce'
import { useLatestRequest } from '@/composables/useLatestRequest'
import {
  ORGANIZATIONS_PER_PAGE,
  organizationsApi,
  useOrganizationsAdmin,
  userLimit,
  type Organization,
  type OrganizationStats,
} from '@/composables/useOrganizationsAdmin'
import { createLogger } from '@/utils/debugUtils'

const NS = 'adminUsers.organizations'
const SEARCH_DELAY_MS = 300
const { t } = useI18n()
const logger = createLogger('OrganizationsPanel')
const { confirm } = useConfirmDialog()
const { organizations, total, page, search, includeInactive, loading, loadFailed, load } = useOrganizationsAdmin()

const formatDate = createDateFormatter()
const columns = computed(() => [
  { key: 'name', label: t(`${NS}.name`) },
  { key: 'max_users', label: t(`${NS}.maxUsers`), formatter: (value: unknown) => limitText(value) },
  { key: 'created_at', label: t(`${NS}.createdAt`), formatter: (value: unknown) => formatDate(value as string) },
  { key: 'is_active', label: t('adminUsers.colStatus') },
])
const pages = computed(() => Math.ceil(total.value / ORGANIZATIONS_PER_PAGE))

function limitText(value: unknown): string {
  return String(userLimit({ max_users: value } as Organization) ?? t(`${NS}.noLimit`))
}

const settledSearch = useDebounce(search, SEARCH_DELAY_MS)
watch([settledSearch, includeInactive], () => {
  if (page.value === 1) void load()
  else page.value = 1
})
watch(page, () => void load())

// How much an organization is used: read when its row is opened.
const expanded = ref<string | null>(null)
const use = ref<OrganizationStats | null>(null)
const useFailed = ref(false)
const useRequest = useLatestRequest()

async function toggleUse(id: string): Promise<void> {
  const token = useRequest.begin()
  expanded.value = expanded.value === id ? null : id
  use.value = null
  useFailed.value = false
  if (!expanded.value) return
  try {
    const found = await organizationsApi.stats(id)
    if (useRequest.isCurrent(token)) use.value = found
  } catch (err) {
    logger.error('Could not read the use of the organization', err)
    if (useRequest.isCurrent(token)) useFailed.value = true
  }
}

const formOpen = ref(false)
const editing = ref<string | null>(null)

function edit(id: string | null): void {
  editing.value = id
  formOpen.value = true
}

function saved(): void {
  formOpen.value = false
  void load()
}

const busy = ref(false)
const failure = ref('')

/** Turn an organization off, or delete it, after a confirmation. The list is read again also after a failure. */
async function change(kind: 'deactivate' | 'remove', organization: Organization): Promise<void> {
  const name = organization.name
  if (!(await confirm({ title: t(`${NS}.${kind}Title`), message: t(`${NS}.${kind}Confirm`, { name }) }))) return
  busy.value = true
  failure.value = ''
  try {
    await organizationsApi[kind](organization.id)
  } catch (err) {
    logger.error(`Could not ${kind} the organization`, err)
    failure.value = httpErrorText(err, t(`${NS}.${kind}Failed`, { name }))
  } finally {
    busy.value = false
  }
  await load()
}

onMounted(load)
</script>
