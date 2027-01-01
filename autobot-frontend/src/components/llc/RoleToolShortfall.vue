<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  #14844: which of a role's workflows lack tools. "missing: X", "not measured", or nothing. A read
  that failed says so: silence here would read as "the role is equipped". The page remounts this when
  the role's tools or workflows change.
-->
<script setup lang="ts">
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton } from '@autobot/ui'
import { processToolText } from '@/composables/llc/orgCanvasTools'
import { useToolShortfall } from '@/composables/llc/useToolShortfall'

const props = defineProps<{ companyId: string; roleId: string }>()
const { t } = useI18n()
const { rows, error, load } = useToolShortfall(() => props.companyId)
watch(
  () => [props.companyId, props.roleId],
  () => {
    if (props.companyId) void load()
  },
  { immediate: true },
)

const gaps = computed(() =>
  (rows.value ?? []).filter((row) => row.role_id === props.roleId && row.state !== 'ok'),
)
const text = (row: { state: string; missing: string[]; measured: boolean }): string =>
  processToolText({ tool_state: row.state, missing_tools: row.missing, tools_measured: row.measured }, t)
</script>

<template>
  <div class="mt-2" data-testid="role-tool-shortfall">
    <div v-if="error" class="flex flex-col items-start gap-2" data-testid="role-tool-shortfall-failed">
      <BaseAlert variant="warning" :message="t('llc.toolScreens.shortfallFailed')" />
      <BaseButton variant="secondary" size="sm" data-testid="role-tool-shortfall-retry" @click="load()">
        {{ t('common.retry') }}
      </BaseButton>
    </div>
    <p v-else-if="!rows" class="m-0 text-sm text-autobot-text-muted" role="status">
      {{ t('llc.toolScreens.checking') }}
    </p>
    <ul v-else-if="gaps.length" class="m-0 ps-4 text-sm">
      <li v-for="row in gaps" :key="row.workflow_id" :data-testid="`tool-gap-${row.workflow_id}`">
        {{ row.workflow_id }}: {{ text(row) }}
      </li>
    </ul>
  </div>
</template>
