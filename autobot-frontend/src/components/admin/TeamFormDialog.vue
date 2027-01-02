<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- TeamFormDialog (#22216): makes a team in one organization. The person who makes it becomes its owner. -->
<template>
  <BaseModal
    :model-value="open"
    :title="t(`${NS}.new`)"
    :close-label="t('ui.modal.closeDialog')"
    :width="520"
    :locked="saving"
    @close="emit('close')"
  >
    <form id="team-form" class="flex flex-col gap-4" @submit.prevent="save">
      <BaseInput v-model="name" required name="name" :label="t(`${NS}.name`)" :helper-text="t(`${NS}.ownerHint`)" />
      <BaseInput v-model="description" name="description" :label="t(`${NS}.description`)" />
      <BaseAlert v-if="failure" variant="error" :message="failure" data-testid="team-save-failed" />
    </form>
    <template #actions>
      <BaseButton variant="secondary" :disabled="saving" @click="emit('close')">{{ t('common.cancel') }}</BaseButton>
      <BaseButton type="submit" form="team-form" :disabled="saving || !name.trim()">{{ t('common.create') }}</BaseButton>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseInput, BaseModal, httpErrorText, isHttpError } from '@autobot/ui'
import { teamsApi } from '@/composables/useTeamsAdmin'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{ open: boolean; organizationId: string }>()
const emit = defineEmits<{ close: []; saved: [] }>()

const NS = 'adminUsers.teams'
const { t } = useI18n()
const logger = createLogger('TeamFormDialog')

const name = ref('')
const description = ref('')
const saving = ref(false)
const failure = ref('')

watch(() => props.open, () => {
  name.value = description.value = failure.value = ''
})

async function save(): Promise<void> {
  if (saving.value || !name.value.trim()) return
  saving.value = true
  failure.value = ''
  try {
    await teamsApi.create(props.organizationId, name.value.trim(), description.value.trim())
    emit('saved')
  } catch (err) {
    logger.error('Could not make the team', err)
    failure.value = isHttpError(err) && err.status === 409 ? t(`${NS}.duplicate`) : httpErrorText(err, t(`${NS}.saveFailed`))
  } finally {
    saving.value = false
  }
}
</script>
