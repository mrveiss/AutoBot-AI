<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  VoiceCloneTryOut -- "try this voice" in the add-voice dialog (#23397): speaks the typed text once in the chosen
  recording's voice through `POST /voice/clone-voice`, with the same consent attestation as creating the profile.
  The recording and the spoken result are not stored. Played through Web Audio, so no media URL is needed.
-->
<template>
  <div class="flex flex-col gap-[var(--spacing-xs)]">
    <label :for="inputId" class="text-sm text-secondary">{{ $t('voice.tryOut.label') }}</label>
    <input :id="inputId" v-model="text" type="text" class="input w-full" data-testid="try-voice-text" />
    <BaseButton size="sm" variant="secondary" :disabled="!ready" data-testid="try-voice" @click="tryVoice">
      {{ running ? $t('voice.tryOut.running') : $t('voice.tryOut.button') }}
    </BaseButton>
    <p v-if="errorKey" class="m-0 text-sm text-autobot-error" role="alert">{{ $t(errorKey) }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import { BaseButton } from '@autobot/ui'
import appConfig from '@/config/AppConfig.js'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { appendConsent } from '@/composables/voiceConsentForm'
import { TEXT_TOO_LONG_CODE } from '@/composables/voiceSocketSentences'
import { PROVIDER_CANNOT_CODE, PROVIDER_CANNOT_KEY, SPEECH_NOT_CONFIGURED_CODE } from '@/composables/voiceSpeechSetup'
import { textRefused } from '@/composables/voiceTextLimit'
import { VOICE_CONSENT_REQUIRED_CODE, type ConsentAttestation } from '@/composables/useVoiceProfiles'

const props = defineProps<{ audio: Blob | null; filename: string; consent: ConsentAttestation | null }>()

const logger = createLogger('VoiceCloneTryOut')
const inputId = `try-voice-${useId()}`
const text = ref('')
const running = ref(false)
const errorKey = ref('')
const ready = computed(() => Boolean(text.value.trim() && props.audio && props.consent) && !running.value)

let player: AudioContext | null = null
let unmounted = false
let attempt = 0 // moves on when what was asked for changes, so an earlier answer is dropped

function stop(): void {
  void player?.close()
  player = null
}

onBeforeUnmount(() => {
  unmounted = true
  stop()
})

watch([() => props.audio, () => props.filename, () => props.consent, text], () => {
  attempt += 1
  running.value = false
  errorKey.value = ''
  stop()
})

async function play(response: Response, asked: number): Promise<void> {
  const bytes = await response.arrayBuffer()
  if (unmounted || asked !== attempt) return
  stop()
  const context = new AudioContext()
  player = context
  const source = context.createBufferSource()
  source.buffer = await context.decodeAudioData(bytes)
  if (player !== context) return
  source.connect(context.destination)
  source.start()
}

/** What to show under the button; '' when the shared notice has already said why (#24405). */
async function refusalKey(response: Response): Promise<string> {
  const body = (await response.json().catch(() => null)) as { detail?: { code?: string } } | null
  const code = body?.detail?.code
  if (code === TEXT_TOO_LONG_CODE) {
    textRefused()
    return ''
  }
  if (code === SPEECH_NOT_CONFIGURED_CODE) return 'voice.speechNotConfigured'
  if (code === PROVIDER_CANNOT_CODE) return PROVIDER_CANNOT_KEY
  return code === VOICE_CONSENT_REQUIRED_CODE ? 'voice.errors.consentRequired' : 'voice.tryOut.failed'
}

async function tryVoice(): Promise<void> {
  if (!ready.value || !props.audio || !props.consent) return
  const asked = ++attempt
  running.value = true
  errorKey.value = ''
  const form = new FormData()
  form.append('text', text.value.trim())
  form.append('reference_audio', props.audio, props.filename)
  appendConsent(form, props.consent)
  try {
    const response = await apiClient.callRaw('post', '/api/voice/clone-voice', {
      body: form,
      timeout: appConfig.getTimeout('long'), // synthesis takes longer than the client's default
    })
    if (response.ok) return await play(response, asked)
    const refusal = await refusalKey(response)
    if (asked === attempt) errorKey.value = refusal
  } catch (e) {
    logger.error('Trying the voice failed:', e)
    if (asked === attempt) errorKey.value = 'voice.tryOut.failed'
  } finally {
    if (asked === attempt) running.value = false
  }
}
</script>
