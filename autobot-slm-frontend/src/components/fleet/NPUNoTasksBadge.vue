// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Author: mrveiss

<script setup lang="ts">
/**
 * NPUNoTasksBadge - says beside a worker's state that the worker takes no task (#24465)
 *
 * Shown only for an empty list. A worker that sends no list is older: nothing is known, and nothing is said.
 */

import { computed } from 'vue'
import { BaseBadge } from '@autobot/ui'
import type { NPUNodeStatus } from '@/types/slm'

const props = defineProps<{
  npuStatus?: NPUNodeStatus
}>()

const takesNoTasks = computed(() => props.npuStatus?.capabilities?.taskTypes?.length === 0)
</script>

<template>
  <BaseBadge v-if="takesNoTasks" variant="warning" size="sm">
    {{ $t('fleet.takesNoTasks') }}
  </BaseBadge>
</template>
