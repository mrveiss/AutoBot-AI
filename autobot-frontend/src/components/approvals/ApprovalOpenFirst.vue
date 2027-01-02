<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ApprovalOpenFirst — stands beside an Approve button that waits for the details to be opened (#24661).
  It says why the button waits and opens them in one click. Its id is what Approve names in
  `aria-describedby`. The focus moves to the card, as this button leaves the page once used.
-->
<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import { focusCard } from '@/composables/useApprovalVersions'

const props = defineProps<{ cardId: string }>()
const emit = defineEmits<{ open: [] }>()

const { t } = useI18n()

async function open(): Promise<void> {
  emit('open')
  await focusCard(props.cardId)
}
</script>

<template>
  <BaseButton variant="secondary" size="sm" data-testid="approval-open-first" @click="open">
    {{ t('approvals.details.openToApprove') }}
  </BaseButton>
</template>
