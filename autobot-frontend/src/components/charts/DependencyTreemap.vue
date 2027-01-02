<!--
  AutoBot - AI-Powered Automation Platform
  Copyright (c) 2025 mrveiss
  Author: mrveiss

  DependencyTreemap.vue - Treemap visualization for external dependencies
-->
<template>
  <BaseChart
    type="treemap"
    :height="height"
    :series="chartSeries"
    :options="chartOptions"
    :title="title ?? $t('charts.dependencyTreemap.title')"
    :subtitle="subtitle ?? $t('charts.dependencyTreemap.subtitle')"
    :loading="loading"
    :error="error"
  />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import BaseChart from './BaseChart.vue'
import type { ApexOptions, ApexFormatterOpts } from 'apexcharts'
import { getCssVar } from '@/composables/useCssVars'

const { t } = useI18n()

interface DependencyData {
  package: string
  usage_count: number
}

interface Props {
  data: DependencyData[]
  title?: string
  subtitle?: string
  height?: number | string
  loading?: boolean
  error?: string
}

const props = withDefaults(defineProps<Props>(), {
  title: undefined,
  subtitle: undefined,
  height: 400,
  loading: false,
  error: ''
})

// Transform data for treemap
const chartSeries = computed(() => [
  {
    data: props.data.map((item) => ({
      x: item.package,
      y: item.usage_count
    }))
  }
])

/** One step of the scale: tiles of *from* to *to* uses in *color*. */
function usageRange(from: number, to: number, color: string) {
  return { from, to, color, foreColor: getCssVar('--text-primary', '#e2e8f0') }
}

// Issue #704: Using design tokens with fallbacks for SSR compatibility
const chartOptions = computed<ApexOptions>(() => ({
  chart: {
    type: 'treemap'
  },
  legend: {
    show: false
  },
  // The design's tints, each made to carry the text colour: the status fills left white words at 2.4:1 (#24014)
  colors: [getCssVar('--surface2', '#1e293b')],
  stroke: { width: 1, colors: [getCssVar('--border-strong', '#475569')] },
  plotOptions: {
    treemap: {
      enableShades: false,
      colorScale: {
        ranges: [
          usageRange(0, 10, getCssVar('--surface2', '#1e293b')),
          usageRange(11, 25, getCssVar('--i1t', '#1e293b')),
          usageRange(26, 50, getCssVar('--i2t', '#1e293b')),
          usageRange(51, Number.MAX_SAFE_INTEGER, getCssVar('--i3t', '#1e293b'))
        ]
      }
    }
  },
  dataLabels: {
    enabled: true,
    style: {
      fontSize: '12px',
      fontWeight: 600,
      colors: [getCssVar('--text-primary', '#e2e8f0')]
    },
    background: { enabled: false },
    formatter: (text: string | number | (string | number)[], op?: ApexFormatterOpts) => {
      // apexcharts 5.14 dropped the `[key: string]: any` index signature from
      // ApexFormatterOpts; the treemap data-point `value` is still provided at
      // runtime, so narrow the type to read it (#10091).
      const value = (op as (ApexFormatterOpts & { value?: number }) | undefined)?.value
      return `${text}\n${value ?? ''} ${t('charts.dependencyTreemap.uses')}`
    },
    offsetY: -4
  },
  tooltip: {
    y: {
      formatter: (value: number) => t('charts.dependencyTreemap.tooltipImports', { count: value })
    }
  }
}))
</script>
