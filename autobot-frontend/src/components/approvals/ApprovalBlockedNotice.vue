<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ApprovalBlockedNotice — on a waiting request that can no longer be carried out, with the one reason
  (#24664). `reason` is the server's fixed code. Approve names this notice in `aria-describedby`.
-->
<script setup lang="ts">
import { BaseAlert } from '@autobot/ui'
import { useI18n } from 'vue-i18n'

defineProps<{ reason: string }>()

const { t } = useI18n()
</script>

<template>
  <BaseAlert
    variant="warning"
    :message="t('approvals.blocked.notice', { reason: t(`approvals.blocked.reasons.${reason}`) })"
    data-testid="approval-cannot-run"
  />
</template>
