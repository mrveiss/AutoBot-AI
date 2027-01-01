<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  ChatInputStatusBar -- the line under the chat input: typing hint, character counter (with the room left near the
  limit), voice status, keyboard hint, and the Stop control while a reply is streaming (#17829). Kit button and
  tokens only (#18243).
-->
<template>
  <div class="mt-2 flex items-center justify-between gap-3 text-xs text-[var(--aui-color-text-muted)]">
    <div class="flex items-center gap-3">
      <!-- Minimal mode hides Overseer, Thinking and the model picker: say so when one of them is still active. -->
      <span
        v-if="hiddenActive.length > 0"
        class="only-min items-center gap-1 text-[var(--aui-color-text)]"
        role="status"
        data-testid="hidden-active"
      >
        {{ $t('chat.input.hiddenActive', { options: hiddenActive.join(', ') }) }}
      </span>
      <span v-if="typingVisible" class="inline-flex items-center gap-1 text-[var(--aui-color-primary)]">
        <Icon name="keyboard" size="sm" />
        {{ $t('chat.input.typing') }}
      </span>
      <span
        v-if="characterCount > 0"
        class="font-mono transition-colors"
        :class="nearLimit ? 'font-medium text-[var(--aui-color-warning-text)]' : ''"
        data-testid="character-count"
      >
        {{ characterCount }}/{{ maxCharacters }}<template v-if="nearLimit"> · {{ $t('chat.input.charactersLeft', { count: maxCharacters - characterCount }) }}</template>
      </span>
    </div>

    <div class="flex items-center gap-3">
      <BaseButton
        v-if="store.isTyping"
        variant="secondary"
        size="xs"
        :loading="stopping"
        data-testid="stop-generating"
        @click="stop"
      >
        <template #icon-left><Icon name="stop" size="sm" aria-hidden="true" /></template>
        {{ $t('chat.stopGenerating') }}
      </BaseButton>
      <span v-if="failed" class="text-[var(--aui-color-error-text)]" role="status" data-testid="stop-failed">{{ $t('chat.input.stopFailed') }}</span>
      <span v-if="voiceRecording" class="inline-flex items-center gap-1 text-[var(--aui-color-error-text)]" role="status">
        <Icon name="circle" size="xs" class="animate-pulse fill-current motion-reduce:animate-none" />
        {{ transcribing ? $t('chat.voice.hintTranscribing') : $t('chat.input.recording') }}
      </span>
      <span class="hidden sm:block">{{ $t('chat.input.keyboardHint') }}<span class="adv"> · {{ $t('chat.input.keyboardHintAdvanced') }}</span></span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { useChatStore } from '@/stores/useChatStore'
import { useStopGeneration } from '@/composables/useStopGeneration'

withDefaults(defineProps<{
  typingVisible: boolean
  characterCount: number
  maxCharacters: number
  nearLimit: boolean
  voiceRecording: boolean
  /** The dictation was recorded and its words are being worked out. */
  transcribing?: boolean
  /** Translated names of the options that are on but hidden in Minimal mode. */
  hiddenActive?: string[]
}>(), { transcribing: false, hiddenActive: () => [] })

const store = useChatStore()
const { stopping, failed, stop } = useStopGeneration()
</script>
