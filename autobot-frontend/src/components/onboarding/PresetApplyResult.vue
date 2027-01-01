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
    <h2 class="text-xl font-semibold text-autobot-text-primary mb-2">You're all set!</h2>
    <div v-if="refusedSkills.length" class="refused-skills" data-testid="refused-skills">
      <p class="text-autobot-text-primary mb-2">{{ $t('views.onboarding.skillsRefused') }}</p>
      <ul>
        <li v-for="[name, reason] in refusedSkills" :key="name" class="refused-skills__item">
          <span class="font-semibold text-autobot-text-primary">{{ name }}</span>
          <span dir="auto" class="text-autobot-text-muted">{{ reason }}</span>
        </li>
      </ul>
    </div>
    <p v-else class="text-autobot-text-muted mb-6">
      Your preset has been applied. Head to Chat to start using AutoBot.
    </p>
    <BaseButton @click="goToChat">
      <Icon name="comments" class="mr-2" />Open Chat
    </BaseButton>
  </div>
</template>

<style scoped>
.success-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 3rem;
}

.refused-skills {
  width: 100%;
  margin-bottom: 1.5rem;
  font-size: var(--text-sm);
}

.refused-skills__item {
  display: flex;
  flex-direction: column;
  padding: 0.5rem 0;
  border-bottom: 1px solid var(--border-default);
  overflow-wrap: anywhere;
}
</style>
