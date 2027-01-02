<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  OrganizationFormDialog (#22216): makes an organization, or changes one. Before a change the organization is read
  again, so that the form does not write back what the list showed a while ago.
-->
<template>
  <BaseModal
    :model-value="open"
    :title="t(organizationId ? `${NS}.editTitle` : `${NS}.new`)"
    :close-label="t('ui.modal.closeDialog')"
    :width="520"
    :locked="saving"
    @close="emit('close')"
  >
    <BaseAlert v-if="readFailed" variant="error" :message="t(`${NS}.readFailed`)" data-testid="organization-read-failed" />
    <p v-else-if="reading" role="status" class="m-0 text-sm text-autobot-text-secondary">{{ t('common.loading') }}</p>
    <form v-else id="organization-form" class="flex flex-col gap-4" @submit.prevent="save">
      <BaseInput v-model="name" required name="name" :label="t(`${NS}.name`)" />
      <BaseInput v-if="!organizationId" v-model="slug" name="slug" :label="t(`${NS}.slug`)" :helper-text="t(`${NS}.slugHint`)" />
      <BaseInput v-model="description" name="description" :label="t(`${NS}.description`)" />
      <BaseInput
        v-model="maxUsers"
        type="number"
        name="max-users"
        min="1"
        :label="t(`${NS}.maxUsers`)"
        :helper-text="t(`${NS}.maxUsersHint`)"
        :error="limitIsValid ? undefined : t(`${NS}.maxUsersInvalid`)"
      />
      <BaseAlert v-if="failure" variant="error" :message="failure" data-testid="organization-save-failed" />
    </form>
    <template #actions>
      <BaseButton variant="secondary" :disabled="saving" @click="emit('close')">{{ t('common.cancel') }}</BaseButton>
      <BaseButton type="submit" form="organization-form" :disabled="!canSave">
        {{ t(organizationId ? 'common.save' : 'common.create') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseInput, BaseModal, httpErrorText, isHttpError } from '@autobot/ui'
import { useLatestRequest } from '@/composables/useLatestRequest'
import { organizationsApi, userLimit } from '@/composables/useOrganizationsAdmin'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{
  open: boolean
  /** The organization to change; null makes a new one. */
  organizationId: string | null
}>()
const emit = defineEmits<{ close: []; saved: [] }>()

const NS = 'adminUsers.organizations'
const { t } = useI18n()
const logger = createLogger('OrganizationFormDialog')
const request = useLatestRequest()

const name = ref('')
const slug = ref('')
const description = ref('')
/** Empty: no limit. */
const maxUsers = ref('')
const reading = ref(false)
const readFailed = ref(false)
const saving = ref(false)
const failure = ref('')

const limit = computed(() => (String(maxUsers.value).trim() ? Number(maxUsers.value) : null))
const limitIsValid = computed(() => limit.value === null || (Number.isInteger(limit.value) && limit.value > 0))
const canSave = computed(
  () => !saving.value && !reading.value && !readFailed.value && !!name.value.trim() && limitIsValid.value,
)

function reset(): void {
  name.value = slug.value = description.value = maxUsers.value = failure.value = ''
  reading.value = readFailed.value = false
}

async function fillIn(id: string): Promise<void> {
  const token = request.begin()
  reading.value = true
  try {
    const stored = await organizationsApi.read(id)
    if (!request.isCurrent(token)) return
    name.value = stored.name
    description.value = stored.description ?? ''
    maxUsers.value = String(userLimit(stored) ?? '')
  } catch (err) {
    if (!request.isCurrent(token)) return
    readFailed.value = true
    logger.error('Could not read the organization', err)
  } finally {
    if (request.isCurrent(token)) reading.value = false
  }
}

watch(() => props.open, (isOpen) => {
  request.invalidate()
  reset()
  if (isOpen && props.organizationId) void fillIn(props.organizationId)
}, { immediate: true })

async function save(): Promise<void> {
  if (!canSave.value) return
  saving.value = true
  failure.value = ''
  const values = { name: name.value.trim(), description: description.value.trim(), maxUsers: limit.value }
  try {
    if (props.organizationId) await organizationsApi.update(props.organizationId, values)
    else await organizationsApi.create(values, slug.value.trim())
    emit('saved')
  } catch (err) {
    logger.error('Could not save the organization', err)
    failure.value = isHttpError(err) && err.status === 409 ? t(`${NS}.duplicate`) : httpErrorText(err, t(`${NS}.saveFailed`))
  } finally {
    saving.value = false
  }
}
</script>
