<template>
  <span
    v-if="assessed"
    class="quality-badge"
    :class="qualityClass"
    role="img"
    :aria-label="$t('knowledge.qualityScore.title', { score: (safeScore * 100).toFixed(0) })"
    :title="$t('knowledge.qualityScore.title', { score: (safeScore * 100).toFixed(0) })"
  >
    {{ (safeScore * 100).toFixed(0) }}%
  </span>
  <span
    v-else
    class="quality-badge"
    role="img"
    :aria-label="`${$t('knowledge.healthSummary.qualityScore')}: ${$t('knowledge.qualityScore.notAssessed')}`"
  >
    {{ $t('knowledge.qualityScore.notAssessed') }}
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  score: number | null | undefined
  verificationStatus?: string
}>()

// A stored 0 is the default every new fact gets, so on an unverified one it is no assessment (#22027).
const assessed = computed(
  () => typeof props.score === 'number' && (props.score !== 0 || props.verificationStatus === 'verified'),
)

const safeScore = computed(() => props.score ?? 0)

const qualityClass = computed(() => {
  if (safeScore.value >= 0.8) return 'quality-high'
  if (safeScore.value >= 0.5) return 'quality-medium'
  return 'quality-low'
})
</script>

<style scoped>
.quality-badge {
  display: inline-block;
  padding: var(--spacing-0-5) var(--spacing-2);
  border-radius: var(--radius-xs);
  font-size: var(--text-xs);
  font-weight: 600;
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
  white-space: nowrap;
  color: var(--muted);
}

.quality-high {
  background: var(--color-success-bg);
  color: var(--ok-fg);
  border: 1px solid var(--color-success-border);
}

.quality-medium {
  background: var(--color-warning-bg);
  color: var(--warn-fg);
  border: 1px solid var(--color-warning-border);
}

.quality-low {
  background: var(--color-error-bg);
  color: var(--alert-text);
  border: 1px solid var(--color-error-border);
}
</style>
