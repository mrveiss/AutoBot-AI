<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  VoiceWakeStatus -- where hands-free mode stands with the wake word (#20976): waiting for it, listening for the
  message, or not set up. It says that something was ignored, never what. Text only, so no state rests on colour.
  BaseAlert is the live region.
-->
<template>
  <div data-testid="voice-wake-status">
    <BaseAlert v-if="wakeView" :variant="wakeView.kind === 'notSetUp' ? 'warning' : 'info'" size="compact">
      <p v-if="wakeView.kind === 'notSetUp'" class="m-0">{{ $t('chat.voice.wake.notSetUp') }}</p>
      <p v-else-if="wakeView.kind === 'open'" class="m-0">{{ $t('chat.voice.wake.open') }}</p>
      <template v-else>
        <p class="m-0">
          {{ wakeView.words.length
            ? $t('chat.voice.wake.waiting', { words: wakeView.words.join(', ') })
            : $t('chat.voice.session.waitingForWakeWord') }}
        </p>
        <p v-if="wakeView.ignored" class="m-0" data-testid="voice-wake-ignored">{{ $t('chat.voice.wake.ignored') }}</p>
      </template>
    </BaseAlert>
  </div>
</template>

<script setup lang="ts">
import { BaseAlert } from '@autobot/ui'
import { wakeView } from '@/composables/voiceWakeGate'
</script>
