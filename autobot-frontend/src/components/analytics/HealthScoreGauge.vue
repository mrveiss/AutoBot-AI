<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!-- Issue #772 - Code Intelligence Health Score Gauge -->

<template>
  <div class="health-score-gauge">
    <div class="gauge-container">
      <svg viewBox="0 0 120 80" class="gauge-svg">
        <!-- Background arc -->
        <path
          :d="backgroundArc"
          fill="none"
          stroke="var(--bg-tertiary)"
          stroke-width="12"
          stroke-linecap="round"
        />
        <!-- Score arc -->
        <path
          :d="scoreArc"
          fill="none"
          :stroke="scoreColor"
          stroke-width="12"
          stroke-linecap="round"
          class="score-arc"
        />
      </svg>
      <div class="score-display">
        <span class="score-value">{{ score }}</span>
        <span class="score-grade" :style="{ color: gradeColor }">{{ grade }}</span>
      </div>
    </div>
    <div class="gauge-label">{{ label }}</div>
    <div v-if="statusMessage" class="status-message">{{ statusMessage }}</div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  score: number
  grade: string
  label: string
  statusMessage?: string
}>()

const scoreColor = computed(() => {
  if (props.score >= 90) return 'var(--chart-green)'
  if (props.score >= 80) return 'var(--color-info-dark)'
  if (props.score >= 70) return 'var(--chart-yellow, #f59e0b)'
  if (props.score >= 50) return 'var(--chart-orange, #f97316)'
  return 'var(--chart-red, #ef4444)'
})
// The letter needs a colour that reads as text; the arc keeps the colours of the charts
const gradeColor = computed(() => {
  if (props.score >= 90) return 'var(--ok-fg)'
  if (props.score >= 80) return 'var(--info-fg)'
  return props.score >= 50 ? 'var(--warn-fg)' : 'var(--alert-text)'
})

// SVG arc calculations
const radius = 50
const centerX = 60
const centerY = 70

function polarToCartesian(angle: number) {
  const radians = (angle - 180) * Math.PI / 180
  return {
    x: centerX + radius * Math.cos(radians),
    y: centerY + radius * Math.sin(radians)
  }
}

const backgroundArc = computed(() => {
  const start = polarToCartesian(0)
  const end = polarToCartesian(180)
  return `M ${start.x} ${start.y} A ${radius} ${radius} 0 0 1 ${end.x} ${end.y}`
})

const scoreArc = computed(() => {
  const scoreAngle = (props.score / 100) * 180
  const start = polarToCartesian(0)
  const end = polarToCartesian(scoreAngle)
  // never the large arc: the whole gauge is half a circle
  return `M ${start.x} ${start.y} A ${radius} ${radius} 0 0 1 ${end.x} ${end.y}`
})
</script>

<style scoped>
.health-score-gauge {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: var(--spacing-4);
}

.gauge-container {
  position: relative;
  width: 120px;
  height: 80px;
}

.gauge-svg {
  width: 100%;
  height: 100%;
}

.score-arc {
  transition: stroke-dasharray var(--duration-500) var(--ease-out);
}

.score-display {
  position: absolute;
  bottom: 0;
  left: 50%;
  transform: translateX(-50%);
  text-align: center;
}

.score-value {
  font-size: var(--text-2xl);
  font-weight: var(--font-semibold);
  color: var(--text-primary);
}

.score-grade {
  display: block;
  font-size: var(--text-sm);
  font-weight: var(--font-medium);
}

.gauge-label {
  margin-top: var(--spacing-2);
  font-size: var(--text-sm);
  color: var(--text-secondary);
  font-weight: var(--font-medium);
}

.status-message {
  margin-top: var(--spacing-1);
  font-size: var(--text-xs);
  color: var(--text-tertiary);
  text-align: center;
  max-width: 150px;
}
</style>
