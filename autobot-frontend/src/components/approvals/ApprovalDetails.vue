<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ApprovalDetails — the rest of what is being approved, as plain text, closed until asked for (#23882).
  Its owner holds `open`.
-->
<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

const props = defineProps<{ open: boolean; content: unknown }>()
defineEmits<{ toggle: [] }>()

const { t } = useI18n()

const text = computed(() => {
  try {
    return JSON.stringify(props.content, null, 2)
  } catch {
    return String(props.content)
  }
})
</script>

<template>
  <div>
    <BaseButton variant="secondary" size="sm" :aria-expanded="open" data-testid="approval-details-toggle" @click="$emit('toggle')">
      {{ open ? t('approvals.details.hide') : t('approvals.details.show') }}
    </BaseButton>
    <pre
      v-if="open"
      class="m-0 max-h-80 overflow-auto whitespace-pre-wrap break-all rounded-md border border-autobot-border bg-autobot-bg-elevated p-3 text-xs"
      role="group"
      tabindex="0"
      :aria-label="t('approvals.details.label')"
    >{{ text }}</pre>
  </div>
</template>
