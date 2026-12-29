<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- Author: mrveiss -->
<!--
  What a maintenance delete request came to (#21383): sent for approval, already waiting, sent back, or nothing to
  remove. Nothing has been removed in any of these.
-->
<template>
  <BaseAlert
    bordered
    :variant="outcome.state === 'waiting' || outcome.state === 'sentBack' ? 'warning' : 'info'"
    data-testid="maintenance-proposal"
  >
    <p>{{ t(`knowledge.maintenanceProposal.${outcome.state}`, { count: outcome.proposed }) }}</p>
    <p v-for="key in details" :key="key">
      {{ t(`knowledge.maintenanceProposal.${key}`, { count: outcome[key] }) }}
    </p>
    <router-link v-if="outcome.state === 'proposed' || outcome.state === 'waiting'" :to="approvalsLink">{{ t('admin.cleanup.openApprovals') }}</router-link>
  </BaseAlert>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert } from '@autobot/ui'
import { useApprovalsLink } from '@/composables/useApprovalsLink'
import type { MaintenanceOutcome } from '@/utils/maintenanceProposal'

const props = defineProps<{ outcome: MaintenanceOutcome }>()

const { t } = useI18n()

const COUNTS = ['remaining', 'differing', 'differingContent', 'preserved', 'notChecked'] as const
const details = computed(() => COUNTS.filter((key) => props.outcome[key] > 0))

const approvalsLink = useApprovalsLink()
</script>
