<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ApprovalChangedNotice — the request on screen is not the one first shown (#23882). Its owner keeps
  the decision buttons disabled until `read`, and marks its card `data-approval-card` with `tabindex="-1"`:
  focus goes there, since the button that had it is gone.
-->
<script setup lang="ts">
import { BaseAlert, BaseButton } from '@autobot/ui'
import { nextTick } from 'vue'
import { useI18n } from 'vue-i18n'

defineProps<{ fields?: string[] }>()
const emit = defineEmits<{ read: [] }>()

const { t } = useI18n()

async function read(event: MouseEvent): Promise<void> {
  const card = (event.currentTarget as HTMLElement).closest<HTMLElement>('[data-approval-card]')
  emit('read')
  await nextTick()
  card?.focus()
}
</script>

<template>
  <BaseAlert variant="warning" data-testid="approval-changed">
    <p>{{ t('approvals.version.changed') }}</p>
    <p v-if="fields?.length" data-testid="approval-changed-fields">
      {{ t('approvals.version.fields', { fields: fields.join(', ') }) }}
    </p>
    <template #actions>
      <BaseButton variant="secondary" size="sm" data-testid="approval-changed-read" @click="read">
        {{ t('approvals.version.read') }}
      </BaseButton>
    </template>
  </BaseAlert>
</template>
