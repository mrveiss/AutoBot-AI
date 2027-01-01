<template>
  <div v-if="hasData"><!-- A plain outer element: the header's responsive classes (hidden sm:flex) must not land on BaseTooltip, whose own display wins. -->
    <BaseTooltip :text="tooltip" placement="bottom">
      <template #default="{ describedby }">
        <!-- Text stacked above the bar, a column at least 120px wide (mockup) -->
        <div class="ctx-indicator flex min-w-[7.5rem] select-none flex-col gap-1" tabindex="0" :aria-describedby="describedby">
          <span class="whitespace-nowrap font-mono text-xs" :class="textClass">
            {{ isSummarizing ? t('chat.contextWindow.summarizing') : `${formattedUsed} / ${formattedMax}` }}
          </span>
          <!-- BaseProgress fills its container; the wrapper sets the 6px thickness token. -->
          <div class="w-full [--aui-progress-block-size:0.375rem]" :class="{ 'animate-pulse': isSummarizing }">
            <BaseProgress
              :variant="variant"
              :value="usagePercent"
              :label="t('chat.contextWindow.ariaLabel', { used: formattedUsed, max: formattedMax })"
            />
          </div>
        </div>
      </template>
    </BaseTooltip>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseProgress, BaseTooltip, ownValue } from '@autobot/ui'
import type { SemanticVariant } from '@autobot/ui'

interface Props {
  tokensUsed: number
  contextWindow: number
  usagePercent: number
  isWarning: boolean
  isCritical: boolean
  hasData: boolean
  isSummarizing?: boolean // GH#9043: context overflow protection status
}

const props = defineProps<Props>()
const { t } = useI18n()

function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`
  return String(n)
}

/** Summarizing wins over the usage band; otherwise warning and critical map onto the kit variants. */
const variant = computed<SemanticVariant>(() => {
  if (props.isSummarizing) return 'info'
  if (props.isCritical) return 'error'
  return props.isWarning ? 'warning' : 'success'
})

const TEXT_CLASS: Record<string, string> = {
  warning: 'text-[var(--aui-color-warning-text)]',
  error: 'text-[var(--aui-color-error-text)]',
  info: 'text-[var(--aui-color-info-text)]',
}
const textClass = computed(() => ownValue(TEXT_CLASS, variant.value, 'text-[var(--aui-color-text-muted)]'))

const formattedUsed = computed(() => formatTokens(props.tokensUsed))
const formattedMax = computed(() => formatTokens(props.contextWindow))

const tooltip = computed(() =>
  t('chat.contextWindow.tooltip', {
    used: props.tokensUsed.toLocaleString(),
    max: props.contextWindow.toLocaleString(),
    percent: props.usagePercent.toFixed(1),
  }),
)
</script>
