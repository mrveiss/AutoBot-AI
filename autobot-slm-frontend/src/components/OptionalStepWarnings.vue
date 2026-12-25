<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  The optional post-sync steps that failed in the last sync (#23661), shown on every page. The sync itself succeeded,
  so nothing else on the page would say so.
-->
<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert } from '@autobot/ui'
import { lastSyncActions } from '@/composables/syncActions'

const { t } = useI18n()
const failed = computed(() => lastSyncActions.value.filter((a) => a.category === 'optional' && a.success === false))
</script>

<template>
  <BaseAlert v-for="action in failed" :key="`${action.node_id}-${action.label}`" variant="warning" class="m-4"
    data-testid="optional-step-warning">
    {{ t('codeSyncView.optionalStepFailed', { step: action.label, node: action.node_id, reason: action.error ?? '' }) }}
  </BaseAlert>
</template>
