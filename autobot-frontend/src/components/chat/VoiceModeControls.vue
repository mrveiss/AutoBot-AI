<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  VoiceModeControls -- the voice UI header's mode controls (#22349): the conversation-mode select on the kit
  `BaseSelectMenu`, the language badge (#1334) and, for the two transports that have one, the connection dot with
  its tooltip. Presentational; shared by the voice panel and the voice overlay. The caller applies the mode.
-->
<template>
  <div class="flex items-center gap-2">
    <BaseSelectMenu
      :model-value="mode"
      :options="options"
      :label="$t('chat.voice.conversationMode')"
      size="sm"
      variant="subtle"
      data-testid="voice-mode"
      @update:model-value="emit('update:mode', $event as ConversationMode)"
    />
    <span v-if="lookupFailed" class="flex items-center gap-1 text-xs" role="alert" data-testid="voice-provider-failed">
      {{ $t('chat.voice.realtimeWebrtc') }}: {{ $t('common.errorBoundary.fetchError') }}
      <BaseButton size="sm" variant="ghost" @click="retryLookup">{{ $t('common.retry') }}</BaseButton>
    </span>
    <BaseTooltip :text="$t('chat.voice.languageLabel')">
      <template #default="{ describedby }">
        <BaseBadge variant="info" size="sm" :aria-describedby="describedby" data-testid="voice-language">
          <template #icon><Icon name="globe" /></template>
          {{ language.toUpperCase() }}
        </BaseBadge>
      </template>
    </BaseTooltip>
    <BaseTooltip v-if="connection" :text="connectionText">
      <template #default="{ describedby }">
        <span
          class="inline-block size-2 rounded-full transition-colors"
          :class="connection.connected ? 'bg-[var(--aui-color-success)]' : 'bg-[color-mix(in_srgb,var(--aui-color-error)_60%,transparent)]'"
          role="img"
          :aria-label="$t('chat.voice.connectionLabel', { status: connectionText })"
          :aria-describedby="describedby"
          data-testid="voice-connection"
        ></span>
      </template>
    </BaseTooltip>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge, BaseButton, BaseSelectMenu, BaseTooltip } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { useRealtimeProvider } from '@/composables/useRealtimeProvider'
import type { ConversationMode } from '@/composables/useVoiceConversation'
import type { VoiceConnection } from '@/composables/chat/useVoiceConversationView'

const props = defineProps<{ mode: ConversationMode; language: string; connection: VoiceConnection | null }>()
const emit = defineEmits<{ 'update:mode': [mode: ConversationMode] }>()

const { t } = useI18n()
const MODES: { value: ConversationMode; label: string }[] = [
  { value: 'walkie-talkie', label: 'chat.voice.walkieTalkie' },
  { value: 'hands-free', label: 'chat.voice.handsFree' },
  { value: 'full-duplex', label: 'chat.voice.fullDuplex' },
  { value: 'realtime-webrtc', label: 'chat.voice.realtimeWebrtc' },
]
// Realtime sends audio to a cloud provider, so the option names it and is disabled without one (#17736).
const { name: providerName, unusable, missing, failed: lookupFailed, retry: retryLookup } = useRealtimeProvider()
// A chosen provider that cannot take a call, or nothing chosen; while neither is known, the plain name
const realtimeOff = (label: string): string => {
  if (unusable.value) return t('chat.voice.realtimeProviderOff', { label, name: unusable.value })
  return missing.value ? t('chat.voice.realtimeNotConfigured', { label }) : label
}
const options = computed(() =>
  MODES.map((m) => {
    const label = t(m.label)
    if (m.value !== 'realtime-webrtc') return { value: m.value, label }
    return providerName.value
      ? { value: m.value, label: `${label} · ${providerName.value}` }
      : { value: m.value, label: realtimeOff(label), disabled: true }
  })
)
const connectionText = computed(() =>
  props.connection?.connected ? t('chat.voice.connected') : t('chat.voice.disconnected')
)
</script>
