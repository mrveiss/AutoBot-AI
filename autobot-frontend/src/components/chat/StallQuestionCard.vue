<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  StallQuestionCard -- the question a stalled chat turn asks its person (#21022), as a warn-tinted card of the
  Refined approval family (#18243): kit button and input, tokens only.
-->
<template>
  <div
    class="flex flex-col gap-2 rounded-[var(--aui-radius-lg)] border border-[var(--aui-color-warning)] bg-[color-mix(in_srgb,var(--aui-color-warning)_8%,var(--aui-color-surface))] px-4 py-3 text-[var(--aui-color-text)]"
    :class="{ 'opacity-80': answered }" role="group" :aria-label="$t('chat.stallQuestion.title')">
    <div class="flex items-center gap-2 font-semibold">
      <Icon name="question-circle" />
      <span>{{ $t('chat.stallQuestion.title') }}</span>
    </div>
    <p class="m-0">{{ message.content }}</p>
    <p v-if="answered" class="m-0">
      {{ answerText ? $t('chat.stallQuestion.answered', { answer: answerText }) : $t('chat.stallQuestion.stopped') }}
    </p>
    <form v-else @submit.prevent="send(draft.trim())">
      <p v-if="failure" class="m-0 text-[var(--aui-color-error-text)]" role="alert">{{ $t(FAILURE_KEYS[failure]) }}</p>
      <BaseInput v-model="draft" :label="$t('chat.stallQuestion.answerLabel')" :placeholder="$t('chat.stallQuestion.placeholder')" />
      <div class="mt-2 flex gap-2">
        <BaseButton type="submit" variant="primary" size="sm" :disabled="submitting || !draft.trim()">
          {{ $t('chat.stallQuestion.send') }}
        </BaseButton>
        <BaseButton variant="outline" size="sm" :disabled="submitting" @click="send('')">
          {{ $t('chat.stallQuestion.stop') }}
        </BaseButton>
      </div>
    </form>
  </div>
</template>

<script setup lang="ts">
// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The question a stalled chat turn asks its person (#21022); an empty answer means "stop here". */
import { computed, ref } from 'vue'
import { BaseButton, BaseInput } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { setStallDraft, useStallDraft } from '@/composables/chat/useStallDraft'
import { ResumeRejectedError, useStallAnswer } from '@/composables/useGraphApproval'
import type { ChatMessage } from '@/stores/useChatStore'

const props = defineProps<{ message: ChatMessage }>()

const answerStallQuestion = useStallAnswer()
const draft = useStallDraft(() => props.message.id) // outside the card: scrolling it out of the virtual window unmounts it (#21793)
const answered = computed(() => props.message.metadata?.answered === true)
const answerText = computed(() => String(props.message.metadata?.answer_text ?? ''))
const submitting = ref(false)
type Failure = 'failed' | 'blocked' | 'stale'
const FAILURE_KEYS: Record<Failure, string> = {
  failed: 'chat.stallQuestion.failed',
  blocked: 'chat.stallQuestion.blocked',
  stale: 'chat.stallQuestion.stale',
}
const failure = ref<Failure | null>(null)

/** Why a rejected answer did not go through: a policy block asks for different words, a stale question cannot be retried. */
function failureKey(error: unknown): Failure {
  const status = error instanceof ResumeRejectedError ? error.status : 0
  return status === 400 ? 'blocked' : status === 409 ? 'stale' : 'failed'
}

async function send(text: string): Promise<void> {
  submitting.value = true
  failure.value = null
  try {
    await answerStallQuestion(props.message, text)
    setStallDraft(props.message.id, '') // sent: the draft is spent (#21793)
  } catch (error) {
    failure.value = failureKey(error) // not accepted: the form stays so the person can try again
  } finally {
    submitting.value = false
  }
}
</script>
