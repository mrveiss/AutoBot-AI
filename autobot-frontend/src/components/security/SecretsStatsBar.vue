<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- The secrets page's totals bar, moved out of SecretsManager.vue (#23307); styled with shared utilities, no local style block. -->
<template>
  <div class="flex gap-6 px-6 py-4 bg-autobot-bg-secondary border-b border-autobot-border">
    <div class="flex items-center gap-2">
      <Icon name="key" size="sm" class="text-autobot-text-muted" />
      <span class="font-semibold text-autobot-text-primary">{{ stats.total_secrets }}</span>
      <span class="text-sm text-autobot-text-tertiary">{{ $t('security.secretsManager.statsTotal') }}</span>
    </div>
    <div class="flex items-center gap-2">
      <Icon name="globe" size="sm" class="text-autobot-text-muted" />
      <span class="font-semibold text-autobot-text-primary">{{ stats.by_scope?.general || 0 }}</span>
      <span class="text-sm text-autobot-text-tertiary">{{ $t('security.secretsManager.scopeGeneral') }}</span>
    </div>
    <div class="flex items-center gap-2">
      <Icon name="comments" size="sm" class="text-autobot-text-muted" />
      <span class="font-semibold text-autobot-text-primary">{{ stats.by_scope?.chat || 0 }}</span>
      <span class="text-sm text-autobot-text-tertiary">{{ $t('security.secretsManager.scopeChat') }}</span>
    </div>
    <div class="flex items-center gap-2 text-autobot-warning" v-if="stats.expired_count > 0">
      <Icon name="clock" size="sm" class="text-autobot-warning" />
      <span class="font-semibold">{{ stats.expired_count }}</span>
      <span class="text-sm text-autobot-text-tertiary">{{ $t('security.secretsManager.scopeExpired') }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'

defineProps<{
  stats: { total_secrets: number; by_scope?: Record<string, number>; expired_count: number }
}>()
</script>
