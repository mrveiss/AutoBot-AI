<!--
AutoBot - AI-Powered Automation Platform
Copyright (c) 2025 mrveiss
Author: mrveiss

PresetApplyResult.vue — the result step of the setup wizard (#5061, #24557)
-->

<script lang="ts">
/** `data` of `POST /api/onboarding/apply`; an older server sends no `skills_refused`. */
export interface ApplyResult {
  applied?: {
    skills?: string[]
    skills_refused?: Record<string, string>
  }
}
</script>

<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { computed } from 'vue'
import { useRouter } from 'vue-router'

const props = defineProps<{ result: ApplyResult | null }>()
const router = useRouter()

const refusedSkills = computed(() =>
  Object.entries(props.result?.applied?.skills_refused ?? {})
)

function goToChat() {
  router.push('/chat')
}
</script>

<template>
  <div class="success-card">
    <Icon name="check-circle" class="text-green-400 text-5xl mb-4" />
    <h2 class="text-xl font-semibold text-autobot-text-primary mb-2">{{ $t('views.onboarding.allSet') }}</h2>
    <div v-if="refusedSkills.length" class="w-full mb-6 text-sm" data-testid="refused-skills">
      <p class="text-autobot-text-primary mb-2">{{ $t('views.onboarding.skillsRefused') }}</p>
      <ul>
        <li v-for="[name, reason] in refusedSkills" :key="name" class="flex flex-col py-2 border-b border-autobot-border [overflow-wrap:anywhere]">
          <span class="font-semibold text-autobot-text-primary">{{ name }}</span>
          <span dir="auto" class="text-autobot-text-muted">{{ reason }}</span>
        </li>
      </ul>
    </div>
    <p v-else class="text-autobot-text-muted mb-6">
      {{ $t('views.onboarding.presetApplied') }}
    </p>
    <BaseButton @click="goToChat">
      <Icon name="comments" class="mr-2" />{{ $t('views.onboarding.openChat') }}
    </BaseButton>
  </div>
</template>
