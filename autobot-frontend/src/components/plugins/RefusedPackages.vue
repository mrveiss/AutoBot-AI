<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<!-- Author: mrveiss -->

<!-- Packages the host will not load or enable, each with its reason (#23844). -->
<template>
  <div v-if="packages?.length" class="mb-4 break-words" role="status">
    <p class="text-autobot-text-primary">{{ $t('views.plugins.refusedTitle') }}</p>
    <ul>
      <li v-for="item in packages" :key="item.name"><strong>{{ item.name }}</strong>: {{ item.reason }}</li>
    </ul>
  </div>
</template>

<script setup lang="ts">
import type { RefusedPlugin } from '@/composables/usePlugins'

defineProps<{ packages?: RefusedPlugin[] }>()
</script>
