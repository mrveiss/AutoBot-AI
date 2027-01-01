<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- #14844: what a process node says about its role's tools: "missing: X", "not measured", or nothing. -->
<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { processToolText } from '@/composables/llc/orgCanvasTools'

const props = defineProps<{ data: unknown }>()
const { t } = useI18n()
const text = computed(() => processToolText(props.data, t))
</script>

<template>
  <p v-if="text" class="m-0 truncate text-xs text-autobot-text-secondary" :title="text" :aria-label="text"
    data-testid="process-tool-marker">
    {{ text }}
  </p>
</template>
