<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  ChatInputStatusBar -- the line under the chat input: typing hint, character counter (with the room left near the
  limit, or how much is too much past it), voice status, keyboard hint, and the word that a stop failed (#17829; Stop
  itself is the Send button, #22202). Kit tokens only (#18243).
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
        :class="overLimit ? 'font-medium text-autobot-error' : nearLimit ? 'font-medium text-[var(--aui-color-warning-text)]' : ''"
        data-testid="character-count"
      >
        {{ characterCount }}/{{ maxCharacters }}<template v-if="overLimit"> · {{ $t('chat.input.charactersOver', { count: characterCount - maxCharacters }) }}</template><template v-else-if="nearLimit"> · {{ $t('chat.input.charactersLeft', { count: maxCharacters - characterCount }) }}</template>
      </span>
      <!-- Said once when the limit is passed, not with every letter. -->
      <span class="sr-only" role="status" data-testid="over-limit">{{ overLimit ? $t('chat.input.overLimit') : '' }}</span>
    </div>

    <div class="flex items-center gap-3">
      <span v-if="stopFailed" class="text-[var(--aui-color-error-text)]" role="status" data-testid="stop-failed">{{ $t('chat.input.stopFailed') }}</span>
      <span v-if="voiceRecording" class="inline-flex items-center gap-1 text-[var(--aui-color-error-text)]" role="status">
        <Icon name="circle" size="xs" class="animate-pulse fill-current motion-reduce:animate-none" />
        {{ transcribing ? $t('chat.voice.hintTranscribing') : $t('chat.input.recording') }}
      </span>
      <span class="hidden sm:block">{{ $t(streaming ? 'chat.input.stopHint' : 'chat.input.keyboardHint') }}<span class="adv"> · {{ $t('chat.input.keyboardHintAdvanced') }}</span></span>
    </div>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'

withDefaults(defineProps<{
  typingVisible: boolean
  characterCount: number
  maxCharacters: number
  nearLimit: boolean
  overLimit?: boolean
  /** The server did not take the last request to stop the reply. */
  stopFailed?: boolean
  voiceRecording: boolean
  /** A reply streams: Esc stops it. */
  streaming?: boolean
  /** The dictation was recorded and its words are being worked out. */
  transcribing?: boolean
  /** Translated names of the options that are on but hidden in Minimal mode. */
  hiddenActive?: string[]
}>(), { hiddenActive: () => [], overLimit: false, stopFailed: false, streaming: false, transcribing: false })
</script>
