<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<script setup lang="ts">
/** One found source of KnowledgeResearchPanel, with Reject and, for administrators, Accept (#1256, #18745). */
import { computed } from 'vue'
import { BaseAlert, BaseBadge, BaseButton, BaseCard } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { useUserStore } from '@/stores/useUserStore'
import type { SourceCard } from './knowledgeResearchTypes'

const props = defineProps<{ card: SourceCard }>()
defineEmits<{ accept: []; reject: [] }>()
// Accept adds to the knowledge base, which the server allows administrators only.
const userStore = useUserStore()

const scoreVariant = computed(() => {
  const score = props.card.score ?? 0
  if (score >= 0.8) return 'success'
  return score >= 0.6 ? 'warning' : 'error'
})

const decision = computed(() => {
  if (props.card.alreadyStored) return { variant: 'info', key: 'alreadyStored' } as const
  if (props.card.decision === 'accepted') return { variant: 'success', key: 'accepted' } as const
  return { variant: 'neutral', key: 'rejected' } as const
})
</script>

<template>
  <BaseCard size="sm" :class="{ 'opacity-50': card.decision === 'rejected' }">
    <div class="flex flex-col gap-2">
      <div class="flex items-center justify-between gap-2">
        <span class="truncate font-mono text-xs text-autobot-info">{{ card.domain }}</span>
        <BaseBadge v-if="card.score !== null" :variant="scoreVariant" size="xs">
          {{ (card.score * 100).toFixed(0) }}%
        </BaseBadge>
      </div>

      <p class="line-clamp-2 text-sm font-medium text-autobot-text-primary">{{ card.title }}</p>

      <p v-if="card.snippet" class="line-clamp-3 text-xs text-autobot-text-secondary">{{ card.snippet }}</p>

      <BaseAlert v-if="card.acceptError && !card.decision" variant="error" size="compact" data-testid="accept-error">
        {{ card.acceptError }}
      </BaseAlert>

      <div class="flex flex-wrap items-center justify-between gap-2">
        <a
          :href="card.url"
          target="_blank"
          rel="noopener noreferrer"
          class="flex items-center gap-1 text-xs text-autobot-text-muted hover:text-autobot-info"
        >
          <Icon name="external-link-alt" size="xs" aria-hidden="true" />
          {{ $t('knowledge.research.open') }}
        </a>

        <div v-if="!card.decision" class="flex gap-2">
          <BaseButton
            v-if="userStore.isAdmin"
            variant="success"
            size="xs"
            data-testid="accept"
            :loading="card.accepting"
            :title="$t('knowledge.research.acceptTitle')"
            @click="$emit('accept')"
          >
            <template #icon-left><Icon name="check" size="xs" aria-hidden="true" /></template>
            {{ card.accepting ? $t('knowledge.research.accepting') : $t('knowledge.research.accept') }}
          </BaseButton>
          <BaseButton
            variant="error"
            size="xs"
            data-testid="reject"
            :disabled="card.accepting"
            :title="$t('knowledge.research.rejectTitle')"
            @click="$emit('reject')"
          >
            <template #icon-left><Icon name="times" size="xs" aria-hidden="true" /></template>
            {{ $t('knowledge.research.reject') }}
          </BaseButton>
        </div>

        <BaseBadge v-else :variant="decision.variant" size="sm" data-testid="decision">
          {{ $t(`knowledge.research.${decision.key}`) }}
        </BaseBadge>
      </div>
    </div>
  </BaseCard>
</template>
