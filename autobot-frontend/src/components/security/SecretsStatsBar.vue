<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- The secrets page's totals bar, moved out of SecretsManager.vue unchanged (#23307). -->
<template>
  <div class="stats-bar">
    <div class="stat-item">
      <Icon name="key" />
      <span class="stat-value">{{ stats.total_secrets }}</span>
      <span class="stat-label">{{ $t('security.secretsManager.statsTotal') }}</span>
    </div>
    <div class="stat-item">
      <Icon name="globe" />
      <span class="stat-value">{{ stats.by_scope?.general || 0 }}</span>
      <span class="stat-label">{{ $t('security.secretsManager.scopeGeneral') }}</span>
    </div>
    <div class="stat-item">
      <Icon name="comments" />
      <span class="stat-value">{{ stats.by_scope?.chat || 0 }}</span>
      <span class="stat-label">{{ $t('security.secretsManager.scopeChat') }}</span>
    </div>
    <div class="stat-item warning" v-if="stats.expired_count > 0">
      <Icon name="clock" />
      <span class="stat-value">{{ stats.expired_count }}</span>
      <span class="stat-label">{{ $t('security.secretsManager.scopeExpired') }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'

defineProps<{
  stats: { total_secrets: number; by_scope?: Record<string, number>; expired_count: number }
}>()
</script>

<style scoped>
.stats-bar {
  display: flex;
  gap: var(--spacing-6);
  padding: var(--spacing-4) var(--spacing-6);
  background: var(--bg-secondary);
  border-bottom: 1px solid var(--border-default);
}

.stat-item {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.stat-item .icon {
  color: var(--text-muted);
  width: var(--text-sm); height: var(--text-sm);
}

.stat-item .stat-value {
  font-weight: 600;
  color: var(--text-primary);
}

.stat-item .stat-label {
  font-size: var(--text-sm);
  color: var(--text-tertiary);
}

.stat-item.warning {
  color: var(--color-warning);
}

.stat-item.warning .icon,
.stat-item.warning .stat-value {
  color: var(--color-warning);
}
</style>
