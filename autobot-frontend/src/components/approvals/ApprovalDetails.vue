<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ApprovalDetails — the rest of what is being approved, as plain text, closed until asked for (#23882).
  Its owner holds `open`.
-->
<script setup lang="ts">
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
    <button type="button" class="details-toggle" :aria-expanded="open" data-testid="approval-details-toggle" @click="$emit('toggle')">
      {{ open ? t('approvals.details.hide') : t('approvals.details.show') }}
    </button>
    <pre v-if="open" class="details-text" role="group" tabindex="0" :aria-label="t('approvals.details.label')">{{ text }}</pre>
  </div>
</template>

<style scoped>
.details-toggle {
  font-size: var(--text-xs);
  padding: 0.2rem 0.5rem;
  border: 1px solid var(--border-default);
  border-radius: 0.25rem;
  background: var(--bg-elevated);
  cursor: pointer;
}

.details-text {
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  padding: 0.75rem;
  font-size: var(--text-xs);
  max-height: 20rem;
  overflow: auto;
  margin: 0;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
