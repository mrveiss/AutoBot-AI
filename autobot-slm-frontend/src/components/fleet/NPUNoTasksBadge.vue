// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2026 mrveiss
// Author: mrveiss

<script setup lang="ts">
/**
 * NPUNoTasksBadge - says beside a worker's state that the worker takes no task (#24465)
 *
 * Shown only for an empty list. A worker that sends no list is older: nothing is known, and nothing is said.
 */

import { computed } from 'vue'
import type { NPUNodeStatus } from '@/types/slm'

const props = defineProps<{
  npuStatus?: NPUNodeStatus
}>()

const takesNoTasks = computed(() => props.npuStatus?.capabilities?.taskTypes?.length === 0)
</script>

<template>
  <span
    v-if="takesNoTasks"
    class="px-2 py-1 rounded-sm text-xs font-medium bg-autobot-pill-warn-bg text-autobot-pill-warn-fg"
  >
    {{ $t('fleet.takesNoTasks') }}
  </span>
</template>
