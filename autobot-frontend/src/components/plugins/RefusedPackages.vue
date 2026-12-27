<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<!-- Author: mrveiss -->

<!-- Packages the host will not load or enable, each with its reason (#23844). -->
<template>
  <div v-if="packages?.length" class="refused-packages" role="status">
    <p class="refused-title">{{ $t('views.plugins.refusedTitle') }}</p>
    <ul>
      <li v-for="item in packages" :key="item.name"><strong>{{ item.name }}</strong>: {{ item.reason }}</li>
    </ul>
  </div>
</template>

<script setup lang="ts">
import type { RefusedPlugin } from '@/composables/usePlugins'

defineProps<{ packages?: RefusedPlugin[] }>()
</script>

<style scoped>
.refused-packages {
  margin-bottom: var(--spacing-md);
  overflow-wrap: anywhere;
}

.refused-title {
  color: var(--text-primary);
}
</style>
