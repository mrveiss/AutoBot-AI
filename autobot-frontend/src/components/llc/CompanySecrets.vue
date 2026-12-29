<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  CompanySecrets — the secrets of one company (GH#11388): list, create, rotate and revoke the entries that routines
  and agents bind to by name. Values are write-only, never fetched or displayed after entry.

  A section of the Secrets page (/secrets?view=company&company=<id>, companySecretsSection.ts): /secrets is the one
  place secrets are managed (#21909), and the Company OS sidebar links here. The page remounts it for another company.
  Design: docs/design/mockups/refined-ui/screens/CompanySecrets.dc.html
-->
<template>
  <div class="flex flex-col gap-5" data-testid="company-secrets">
    <LlcBreadcrumb :items="trail" />
    <PageHeader :level="2" size="xl" :title="t('llc.secrets.title')" :subtitle="t('llc.secrets.subtitle')">
      <template #actions>
        <select :class="CONTROL_CLASS" class="max-w-xs" :value="companyId" :aria-label="t('nav.llcSelectCompany')" data-testid="company-select" @change="switchCompany">
          <option v-if="!listed" :value="companyId" :disabled="!companyId">{{ companyId || t('llc.secrets.chooseCompany') }}</option>
          <option v-for="company in companyStore.companies" :key="company.id" :value="company.id">{{ company.name }}</option>
        </select>
        <BaseButton v-if="companyId && !loadError && (isLoading || secrets.length)" variant="primary" :disabled="!secrets.length" data-testid="new-secret" @click="openCreate">
          <Icon name="plus" size="sm" />
          {{ t('llc.secrets.newSecret') }}
        </BaseButton>
      </template>
    </PageHeader>

    <BaseAlert v-if="actionError" variant="error" :message="actionError" data-testid="company-secrets-action-failed" />

    <p v-if="!companyId" class="m-0 text-autobot-text-secondary" data-testid="no-company">{{ t('llc.secrets.noCompany') }}</p>
    <p v-else-if="isLoading && !secrets.length" class="m-0 text-autobot-text-secondary" role="status">{{ t('llc.secrets.loading') }}</p>
    <BaseAlert v-else-if="loadError" variant="error" :message="loadError" data-testid="company-secrets-load-failed">
      <template #actions>
        <BaseButton variant="secondary" size="sm" @click="loadSecrets">{{ t('common.retry') }}</BaseButton>
      </template>
    </BaseAlert>
    <ListEmptyState v-else-if="!secrets.length" icon="key" :title="t('llc.secrets.empty')" :action-label="t('llc.secrets.newSecret')" data-testid="secrets-empty" @action="openCreate" />

    <BaseCard v-else flush :title="t('llc.secrets.sectionTitle')" :subtitle="t('llc.secrets.counts', counts)">
      <BaseTable :columns="columns" :rows="rows" row-key="name" :aria-label="t('llc.secrets.sectionTitle')" :actions-label="t('llc.secrets.colActions')">
        <template #cell-name="{ row }">
          <code :class="{ 'line-through': row.revoked }">{{ row.name }}</code>
        </template>
        <template #cell-value>
          <span :title="t('llc.secrets.valueHidden')"><span aria-hidden="true">••••••••••••</span><span class="sr-only">{{ t('llc.secrets.valueHidden') }}</span></span>
        </template>
        <template #cell-status="{ row }">
          <BaseBadge :variant="row.revoked ? 'neutral' : 'success'" :label="row.revoked ? t('llc.secrets.statusRevoked') : t('llc.secrets.statusActive')" />
        </template>
        <template #actions="{ row }">
          <div class="flex justify-end gap-2">
            <BaseButton variant="outline" size="sm" :disabled="revoking.has(String(row.name))" :aria-label="t('llc.secrets.rotateTitle', { name: row.name })" data-testid="rotate-secret" @click="openRotate(String(row.name))">{{ t('llc.secrets.rotate') }}</BaseButton>
            <BaseButton v-if="!row.revoked" variant="error" size="sm" :disabled="revoking.has(String(row.name))" :aria-label="t('llc.secrets.revokeTitle', { name: row.name })" data-testid="revoke-secret" @click="revokeSecret(String(row.name))">
              {{ t('llc.secrets.revoke') }}
            </BaseButton>
          </div>
        </template>
      </BaseTable>
    </BaseCard>

    <BaseModal
      :model-value="editorOpen"
      :title="rotateName ? t('llc.secrets.rotateTitle', { name: rotateName }) : t('llc.secrets.createTitle')"
      size="sm"
      scrollable
      :close-label="t('common.close')"
      @update:model-value="closeEditor"
    >
      <form class="flex flex-col gap-4" @submit.prevent="submitEditor">
        <BaseInput
          v-model="form.name"
          :label="t('llc.secrets.fieldName')"
          :placeholder="t('llc.secrets.fieldNamePlaceholder')"
          :disabled="!!rotateName"
          autocomplete="off"
          required
          data-testid="secret-name"
        />
        <BaseInput
          v-model="form.value"
          type="password"
          :label="t('llc.secrets.fieldValue')"
          :placeholder="t('llc.secrets.fieldValuePlaceholder')"
          :helper-text="t('llc.secrets.valueHint')"
          autocomplete="new-password"
          required
          data-testid="secret-value"
        />
        <BaseAlert v-if="editorError" variant="error" :message="editorError" data-testid="secret-save-failed" />
        <div class="flex justify-end gap-2">
          <BaseButton type="button" variant="secondary" @click="closeEditor">{{ t('common.cancel') }}</BaseButton>
          <BaseButton type="submit" variant="primary" :disabled="saving" data-testid="secret-save">
            {{ saving ? t('llc.secrets.saving') : t('llc.secrets.save') }}
          </BaseButton>
        </div>
      </form>
    </BaseModal>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import {
  BaseAlert,
  BaseBadge,
  BaseButton,
  BaseCard,
  BaseInput,
  BaseModal,
  BaseTable,
  PageHeader,
  httpErrorText,
  type BaseTableColumn,
} from '@autobot/ui'
import LlcBreadcrumb, { type BreadcrumbItem } from '@/components/llc/LlcBreadcrumb.vue'
import ListEmptyState from '@/components/llc/ListEmptyState.vue'
import { companySecretsLink } from '@/components/llc/companySecretsSection'
import { CONTROL_CLASS } from '@/components/llc/controlClass'
import Icon from '@/components/ui/Icon.vue'
import { useCompanySecretsApi, type CompanySecretSummary } from '@/composables/llc/useCompanySecretsApi'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { useLatestRequest } from '@/composables/useLatestRequest'
import { useLlcCompanyStore } from '@/stores/useLlcCompanyStore'
import { createLogger } from '@/utils/debugUtils'
import { formatDateTime } from '@/utils/formatHelpers'

const props = defineProps<{ companyId: string }>()

const logger = createLogger('CompanySecrets')
const { t } = useI18n()
const router = useRouter()
const { confirm, _resolve: answerConfirm } = useConfirmDialog()
const companyStore = useLlcCompanyStore()
const { listCompanySecrets, saveCompanySecret, revokeCompanySecret } = useCompanySecretsApi(() => props.companyId)

const secrets = ref<CompanySecretSummary[]>([])
const isLoading = ref(false)
const loadError = ref('')
const actionError = ref('')
const revoking = ref<Set<string>>(new Set())
// The dialog belongs to the app: without this it would stay open, and still revoke, after the section is left.
let askingToRevoke = false
// What ends after the section is left says nothing any more, above all not which company is the selected one.
let sectionLeft = false

const editorOpen = ref(false)
const rotateName = ref<string | null>(null)
const saving = ref(false)
const editorError = ref('')
const form = ref({ name: '', value: '' })
// Each editor-open owns a session; a save may close the editor or touch `saving` only while it still owns it.
const editorSession = useLatestRequest()
// A reload after a save and one after a revoke can overlap; only the newest list is shown.
const listRequest = useLatestRequest()

/** The list holds root companies only, so a subsidiary named by the link is offered by its id. */
const listed = computed(() => companyStore.companies.find((company) => company.id === props.companyId))

/** The way back into the company this section was opened from. */
const trail = computed<BreadcrumbItem[]>(() => [
  { label: t('nav.llcCompanies'), to: { name: 'llc-company-select' } },
  // A link needs a company: without one the router refuses it and the section would not show.
  ...(props.companyId ? [{ label: listed.value?.name ?? props.companyId, to: { name: 'llc-company-dashboard', params: { companyId: props.companyId } } }] : []),
  { label: t('llc.secrets.title') },
])

const columns = computed<BaseTableColumn[]>(() => [
  { key: 'name', label: t('llc.secrets.colName') },
  { key: 'value', label: t('llc.secrets.fieldValue') },
  { key: 'version', label: t('llc.secrets.colVersion'), monospace: true },
  { key: 'createdBy', label: t('llc.secrets.colCreatedBy') },
  { key: 'createdAt', label: t('llc.secrets.colCreatedAt'), monospace: true },
  { key: 'status', label: t('llc.secrets.colStatus') },
])

const rows = computed(() =>
  secrets.value.map((secret) => ({
    name: secret.name,
    version: `v${secret.version}`,
    createdBy: secret.created_by_agent_id,
    createdAt: formatDateTime(secret.created_at) || '—',
    revoked: Boolean(secret.revoked_at),
  })),
)

const counts = computed(() => {
  const revoked = secrets.value.filter((secret) => secret.revoked_at).length
  return { active: secrets.value.length - revoked, revoked }
})

function switchCompany(event: Event): void {
  void router.push(companySecretsLink((event.target as HTMLSelectElement).value))
}

async function loadSecrets(): Promise<void> {
  if (!props.companyId || sectionLeft) return
  const request = listRequest.begin()
  isLoading.value = true
  loadError.value = ''
  try {
    const found = (await listCompanySecrets()) ?? []
    if (sectionLeft || !listRequest.isCurrent(request)) return
    secrets.value = found
    // The page's tab leads to the selected company, so the one that opened becomes it.
    companyStore.selectCompany(props.companyId)
  } catch (err) {
    logger.error('Failed to load secrets', err)
    if (listRequest.isCurrent(request)) loadError.value = httpErrorText(err, t('llc.secrets.loadFailed'))
  } finally {
    if (listRequest.isCurrent(request)) isLoading.value = false
  }
}

function openEditor(name: string | null): void {
  editorSession.begin()
  actionError.value = ''
  saving.value = false
  rotateName.value = name
  editorError.value = ''
  form.value = { name: name ?? '', value: '' }
  editorOpen.value = true
}

const openCreate = (): void => openEditor(null)
const openRotate = (name: string): void => openEditor(name)

function closeEditor(): void {
  editorSession.invalidate()
  saving.value = false
  editorOpen.value = false
  form.value = { name: '', value: '' }
}

async function submitEditor(): Promise<void> {
  if (saving.value) return
  const name = form.value.name.trim()
  // The server gives an existing name its next version, so creating it again would replace the value unasked.
  if (!rotateName.value && secrets.value.some((secret) => secret.name === name)) {
    editorError.value = t('llc.secrets.nameExists')
    return
  }
  const session = editorSession.begin()
  saving.value = true
  editorError.value = ''
  try {
    await saveCompanySecret(name, form.value.value)
    if (editorSession.isCurrent(session)) closeEditor()
    await loadSecrets()
  } catch (err) {
    logger.error('Failed to save secret', err)
    if (editorSession.isCurrent(session)) editorError.value = httpErrorText(err, t('llc.secrets.saveFailed'))
  } finally {
    if (editorSession.isCurrent(session)) saving.value = false
  }
}

async function revokeSecret(name: string): Promise<void> {
  askingToRevoke = true
  const confirmed = await confirm({ title: t('llc.secrets.revoke'), message: t('llc.secrets.confirmRevoke', { name }) })
  askingToRevoke = false
  if (!confirmed) return
  revoking.value = new Set(revoking.value).add(name)
  actionError.value = ''
  try {
    await revokeCompanySecret(name)
    await loadSecrets()
  } catch (err) {
    logger.error('Failed to revoke secret', err)
    actionError.value = httpErrorText(err, t('llc.secrets.revokeFailed'))
  } finally {
    const left = new Set(revoking.value)
    left.delete(name)
    revoking.value = left
  }
}

onMounted(() => {
  void loadSecrets()
  if (!companyStore.hasCompanies) void companyStore.fetchCompanies()
})
onBeforeUnmount(() => {
  sectionLeft = true
  if (askingToRevoke) answerConfirm(false)
})
</script>
