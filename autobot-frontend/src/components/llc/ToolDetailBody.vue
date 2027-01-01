<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  The content of a tool's own view (#14852), mounted while the drawer is open and keyed by company and
  tool: a late answer for another tool lands on a part that is gone. Everyone reads; an owner or
  administrator of the company also edits the price (the server checks it again).
-->
<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton } from '@autobot/ui'
import ToolCostForm from './ToolCostForm.vue'
import { useApiClient } from '@/plugins/api'
import { useApiResource } from '@/composables/useApiResource'
import { describeApiError } from '@/composables/llc/apiErrorMessage'
import { ownOriginImage, priceText, webAddress } from '@/composables/llc/toolText'
import { useCompanyMembers } from '@/composables/llc/useCompanyMembers'
import type { components } from '@/types/generated/api'

type ToolCatalogueEntry = components['schemas']['ToolCatalogueEntry']
type ToolUsage = components['schemas']['ToolUsage']
type Role = components['schemas']['CompanyRoleResponse']
interface ToolDetail {
  entry: ToolCatalogueEntry | null
  usage: ToolUsage
  roleNames: Map<string, string>
}

const props = defineProps<{ companyId: string; toolName: string }>()
const emit = defineEmits<{ (e: 'saved'): void }>()
const { t } = useI18n()
const api = useApiClient()
const members = useCompanyMembers(api, () => props.companyId)
const { viewerIsCompanyAdmin, errorMessage: standingError } = members

async function readDetail(): Promise<ToolDetail> {
  const { companyId, toolName } = props
  const [entries, usage, roles] = await Promise.all([
    api.get<ToolCatalogueEntry[]>(`/api/llc/tools/${companyId}`),
    api.get<ToolUsage>(`/api/llc/tools/${companyId}/${encodeURIComponent(toolName)}/usage`),
    api.get<Role[]>(`/api/llc/roles/${companyId}`),
  ])
  if (!Array.isArray(entries) || !Array.isArray(usage?.role_ids) || !Array.isArray(roles)) {
    throw new Error('the tool responses have an unexpected shape')
  }
  return {
    entry: entries.find((e) => e.name === toolName) ?? null,
    usage,
    roleNames: new Map(roles.map((r) => [r.id, r.name])),
  }
}
const { data, error, refresh } = useApiResource(readDetail, { keepPreviousData: false })

onMounted(() => {
  void refresh()
  void members.load()
})

const entry = computed(() => data.value?.entry ?? null)
const address = computed(() => webAddress(entry.value?.url))
const logo = computed(() => ownOriginImage(entry.value?.logo_url))
const needs = computed(() => new Set((data.value?.usage.required_by ?? []).map((p) => p.workflow_id)))
const unsure = computed(() => new Set((data.value?.usage.not_measured ?? []).map((p) => p.workflow_id)))

function onSaved(saved: ToolCatalogueEntry): void {
  if (data.value && saved?.name === data.value.entry?.name) data.value = { ...data.value, entry: saved }
  emit('saved')
}
</script>

<template>
  <div>
    <div v-if="error" class="flex flex-col items-start gap-2" data-testid="tool-detail-failed">
      <BaseAlert variant="error" :message="describeApiError(error, t('llc.toolScreens.loadFailed'))" />
      <BaseButton variant="secondary" size="sm" data-testid="tool-detail-retry" @click="refresh()">
        {{ t('common.retry') }}
      </BaseButton>
    </div>
    <p v-else-if="!data" class="m-0 text-autobot-text-secondary" role="status">{{ t('llc.toolScreens.loading') }}</p>
    <div v-else class="flex flex-col gap-4" data-testid="tool-detail">
      <p v-if="!entry" class="m-0 text-autobot-text-secondary" data-testid="tool-detail-unregistered">
        {{ t('llc.toolScreens.notRegistered') }}
      </p>
      <section v-else class="flex flex-col gap-2">
        <img v-if="logo" :src="logo" alt="" class="h-10 w-10 object-contain" data-testid="tool-detail-logo" />
        <p v-if="entry.description" class="m-0">{{ entry.description }}</p>
        <div v-if="entry.tags.length" class="flex flex-wrap gap-1">
          <BaseBadge v-for="tag in entry.tags" :key="tag" size="sm" variant="neutral">{{ tag }}</BaseBadge>
        </div>
        <a v-if="address" :href="address" target="_blank" rel="noopener noreferrer" class="break-all"
          data-testid="tool-detail-address">{{ address }}</a>
        <p v-else class="m-0 text-autobot-text-secondary">{{ entry.url || t('llc.toolScreens.noAddress') }}</p>
        <p class="m-0" data-testid="tool-detail-price">
          {{ t('llc.toolScreens.priceLabel') }}: {{ priceText(entry.cost, t) }}
        </p>
        <p class="m-0" data-testid="tool-detail-renewal">
          {{ t('llc.toolScreens.renewalDate') }}: {{ entry.renewal_date || t('llc.toolScreens.notRecorded') }}
        </p>
      </section>

      <section>
        <h3 class="m-0 mb-1 text-base">{{ t('llc.toolScreens.roles') }}</h3>
        <p v-if="!data.usage.role_ids.length" class="m-0 text-autobot-text-secondary">
          {{ t('llc.toolScreens.noRoles') }}
        </p>
        <ul v-else class="m-0 ps-4" data-testid="tool-detail-roles">
          <li v-for="id in data.usage.role_ids" :key="id">{{ data.roleNames.get(id) ?? id }}</li>
        </ul>
      </section>
      <section>
        <h3 class="m-0 mb-1 text-base">{{ t('llc.toolScreens.workflows') }}</h3>
        <p v-if="!data.usage.workflow_ids.length" class="m-0 text-autobot-text-secondary">
          {{ t('llc.toolScreens.noWorkflows') }}
        </p>
        <ul v-else class="m-0 ps-4" data-testid="tool-detail-workflows">
          <li v-for="id in data.usage.workflow_ids" :key="id">
            {{ id }}
            <BaseBadge v-if="needs.has(id)" size="sm" variant="warning">{{ t('llc.toolScreens.needsIt') }}</BaseBadge>
            <BaseBadge v-else-if="unsure.has(id)" size="sm" variant="neutral">
              {{ t('llc.toolScreens.notMeasured') }}
            </BaseBadge>
          </li>
        </ul>
      </section>

      <BaseAlert v-if="standingError" variant="warning" :message="standingError">
        <template #actions>
          <BaseButton variant="secondary" size="sm" @click="members.load()">{{ t('common.retry') }}</BaseButton>
        </template>
      </BaseAlert>
      <ToolCostForm v-if="viewerIsCompanyAdmin && entry" :key="`${companyId}:${entry.name}`" :company-id="companyId"
        :entry="entry" @saved="onSaved" />
    </div>
  </div>
</template>
