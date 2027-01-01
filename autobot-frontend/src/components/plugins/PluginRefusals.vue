<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Plugins discovery could not take, each with the backend's reason (#24007). -->

<template>
  <BaseAlert v-if="refused.length" variant="warning" :title="$t('views.plugins.refused')">
    <ul class="m-0 ps-4">
      <li v-for="plugin in refused" :key="plugin.name">
        <strong>{{ plugin.name }}</strong>: {{ plugin.reason }}
      </li>
    </ul>
  </BaseAlert>
</template>

<script setup lang="ts">
import { BaseAlert } from '@autobot/ui'
import type { RefusedPlugin } from '@/composables/usePlugins'

defineProps<{ refused: RefusedPlugin[] }>()
</script>
