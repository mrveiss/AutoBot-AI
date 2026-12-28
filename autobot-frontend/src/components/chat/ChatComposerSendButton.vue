<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ChatComposerSendButton -- the composer's Send button (#18243): the kit primary button with the Refined
  arrow, a loading state while a send is in flight, and the queued-message count badge. While a reply streams the
  same button is Stop (#22202), so the keyboard focus stays on it; when it can do neither it hands the focus over
  (`unavailable`), because a disabled button drops it. The queue count has no producer yet (nothing
  queues chat messages); the badge is kept wired to this prop, default 0.
-->
<template>
  <BaseButton
    ref="button"
    :variant="streaming ? 'secondary' : 'primary'"
    class="min-h-11 min-w-11 px-3 sm:min-h-9 sm:min-w-9"
    :class="{ 'animate-pulse motion-reduce:animate-none': queueLength > 0 }"
    :disabled="isDisabled"
    :loading="isLoading"
    :aria-label="label"
    :data-testid="streaming ? 'stop-generating' : 'send-message'"
    @click="onClick"
  >
    <template v-if="streaming" #icon-left><Icon name="stop" size="sm" aria-hidden="true" /></template>
    <template v-if="streaming">{{ $t('chat.input.stop') }}</template>
    <span v-else-if="!sending && queueLength > 0" class="relative inline-flex" data-testid="send-queue">
      <Icon name="paper-plane" />
      <span class="absolute -end-1 -top-1 inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-[var(--aui-color-error-solid)] text-xs font-semibold text-[var(--aui-color-error-contrast)]" data-testid="send-queue-count">{{ queueLength }}</span>
    </span>
    <Icon v-else-if="!sending" name="paper-plane" aria-hidden="true" />
  </BaseButton>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'

const props = withDefaults(defineProps<{
  canSend: boolean
  sending: boolean
  /** A reply streams in the open chat. */
  streaming?: boolean
  /** The server was asked to stop it. */
  stopping?: boolean
  /** The draft is longer than the limit. */
  overLimit?: boolean
  queueLength?: number
}>(), { streaming: false, stopping: false, overLimit: false, queueLength: 0 })
const emit = defineEmits<{ send: []; stop: []; unavailable: [] }>()

const button = ref<InstanceType<typeof BaseButton>>()
const isDisabled = computed(() => !props.streaming && !props.canSend)
const isLoading = computed(() => (props.streaming ? props.stopping : props.sending))
// Runs before the button is rendered disabled, so the focus is still on it
watch(() => isDisabled.value || isLoading.value, (unavailable) => {
  if (unavailable && button.value?.$el === document.activeElement) emit('unavailable')
})

/** The second click of a double click on Send lands on Stop: it is no wish to stop. */
function onClick(event: MouseEvent): void {
  if (!props.streaming) emit('send')
  else if (event.detail < 2) emit('stop')
}

const { t } = useI18n()
const label = computed(() => {
  if (props.streaming) return t('chat.stopGenerating')
  if (props.sending) return t('chat.input.sending')
  if (props.overLimit) return t('chat.input.overLimit')
  return props.canSend ? t('chat.input.sendMessage') : t('chat.input.enterMessage')
})
</script>
