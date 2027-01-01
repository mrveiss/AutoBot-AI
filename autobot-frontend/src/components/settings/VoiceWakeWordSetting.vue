<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  VoiceWakeWordSetting -- a person's switch "answer only after the wake word" for hands-free mode (#20976).
-->
<template>
  <div>
    <label class="flex items-center gap-[var(--spacing-sm)] cursor-pointer px-[var(--spacing-md)] py-[var(--spacing-sm)]">
      <input type="checkbox" data-testid="wake-word-only" :checked="wakeWordOnly" :aria-describedby="hintId" @change="onChange" />
      <span class="flex-1 text-sm text-autobot-text-primary">{{ $t('voice.wakeWord.label') }}</span>
    </label>
    <p :id="hintId" class="m-0 px-[var(--spacing-md)] pb-[var(--spacing-sm)] text-sm text-secondary">{{ $t('voice.wakeWord.hint') }}</p>
  </div>
</template>

<script setup lang="ts">
import { useId } from 'vue'
import { setWakeWordOnly, wakeWordOnly } from '@/composables/voiceWakePreference'

const hintId = `wake-word-hint-${useId()}`

function onChange(event: Event) {
  setWakeWordOnly((event.target as HTMLInputElement).checked)
}
</script>
