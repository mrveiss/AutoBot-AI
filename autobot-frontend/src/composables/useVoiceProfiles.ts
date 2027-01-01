// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * useVoiceProfiles.ts - Voice profile management composable (#1054)
 * Manages TTS voice selection (built-in + custom voice profiles).
 */

import { ref, computed } from 'vue'
import { isHttpError } from '@autobot/ui'
import type { ApiResourceOutcome } from '@/composables/useApiResource'
import { useFetchEndpoint } from '@/composables/api/useFetchEndpoint'
import { useApiClient } from '@/plugins/api'
import { usePreferences } from '@/composables/usePreferences'
import { createLogger } from '@/utils/debugUtils'
import { getApiBase } from '@/config/ssot-config'
import { useLoadingState } from '@/composables/useLoadingState'
import { appendConsent } from '@/composables/voiceConsentForm'
import { signInNow } from '@/composables/voiceSignIn'
import {
  PROVIDER_CANNOT_CODE,
  PROVIDER_CANNOT_KEY,
  SPEECH_NOT_CONFIGURED_CODE,
  saysNotConfigured,
} from '@/composables/voiceSpeechSetup'

const logger = createLogger('useVoiceProfiles')

/** The speaker's consent a cloned voice carries (#23316); who attested and when come from the backend. */
export interface VoiceConsent {
  self_clone: boolean
  speaker: string | null
  attested_by: string | null
  attested_at: string
}

export interface VoiceProfile {
  id: string
  name: string
  builtin: boolean
  created?: string
  /** `null` for a custom voice created before consent was recorded: shown as "consent not recorded". */
  consent?: VoiceConsent | null
}

/** What the person creating a clone attests: it is their own voice, or the named speaker agreed (#23316). */
export type ConsentAttestation = { self: true } | { self: false; speaker: string }

interface VoicesRaw {
  voices?: VoiceProfile[]
}

interface PersonalityRaw {
  voice_id?: string
  voice_ids?: Record<string, string>
}

const STORAGE_KEY = 'autobot-voice-profile-id'

// Module-level singletons for shared state
const _listed = ref<{ signIn: string; list: VoiceProfile[] }>({ signIn: '', list: [] })
/** The voice list of the sign-in it was asked under: under any other it is empty (#24543). */
const voices = computed<VoiceProfile[]>({
  get: () => (_listed.value.list.length > 0 && _listed.value.signIn === signInNow() ? _listed.value.list : []),
  set: (list) => {
    _listed.value = { signIn: signInNow(), list }
  },
})
// The chosen voice stays with the browser, like the other voice settings: the server judges each named voice (#24385).
const selectedVoiceId = ref<string>(
  localStorage.getItem(STORAGE_KEY) || ''
)
// loading and wrap are module-level to preserve the singleton pattern
const { isLoading: loading, wrap } = useLoadingState()
const error = ref<string | null>(null)
/** An i18n key for a refusal the backend codes, shown translated instead of `error`'s raw text (#23369). */
const errorKey = ref<string | null>(null)
/** The backend's `detail.code` on a 409 delete of a voice a running synthesis holds (`VOICE_IN_USE_CODE`, #23315). */
export const VOICE_IN_USE_CODE = 'voice.in_use'
/** The i18n key shown for that refusal; present in every locale under `voice.errors`. */
const VOICE_IN_USE_KEY = 'voice.errors.inUse'
/** The backend's `detail.code` on a 400 clone with no consent attestation (#23316), and the key shown for it. */
export const VOICE_CONSENT_REQUIRED_CODE = 'voice.consent_required'
const VOICE_CONSENT_REQUIRED_KEY = 'voice.errors.consentRequired'

function clearErrors(): void {
  error.value = null
  errorKey.value = null
}

/** Record a failure; the latest one replaces whichever kind was shown before, so a stale message never hides it. */
function failWith(failure: { text: string } | { key: string }): void {
  error.value = 'text' in failure ? failure.text : null
  errorKey.value = 'key' in failure ? failure.key : null
}
/** The refusals of keeping or deleting a voice that the choice of speech provider causes (#23066), and their keys. */
const PROVIDER_REFUSAL_KEYS: Record<string, string> = {
  [PROVIDER_CANNOT_CODE]: PROVIDER_CANNOT_KEY,
  [SPEECH_NOT_CONFIGURED_CODE]: 'voice.speechNotConfigured',
}

/** Record such a refusal; false for any other failure. */
function failedByProviderChoice(e: unknown): boolean {
  const key = isHttpError(e) ? PROVIDER_REFUSAL_KEYS[e.code ?? ''] : undefined
  if (key) failWith({ key })
  return Boolean(key)
}
// Personality-assigned voice — overrides user selection when set (#1135)
const personalityVoiceId = ref<string>('')
// Per-language voice map from personality profile (#1333)
const personalityVoiceIds = ref<Record<string, string>>({})
const effectiveVoiceId = computed<string>(() => {
  // Voice resolution order (#1333):
  // 1. voice_ids[current_language] (language-specific)
  // 2. voice_id (profile default, backward compatible)
  // 3. User-selected voice (selectedVoiceId)
  const { language } = usePreferences()
  const lang = language.value || 'en'
  const langVoice = personalityVoiceIds.value[lang]
  if (langVoice) return langVoice
  if (personalityVoiceId.value) return personalityVoiceId.value
  return selectedVoiceId.value
})

// GET voices — useFetchEndpoint provides AbortController + race protection
const voicesEndpoint = useFetchEndpoint<VoicesRaw, VoiceProfile[], string>({
  path: '/api/voice/voices',
  label: 'fetchVoices',
  pickData: (raw) => {
    const list = Array.isArray(raw) ? (raw as unknown as VoiceProfile[]) : raw.voices
    // A 200 without a voice list is a malformed answer, not a zero-voice
    // deployment: fail it so the caller sees a failed outcome (#11802).
    if (!Array.isArray(list)) {
      throw new Error('fetchVoices returned no voices list')
    }
    return list
  },
  onSuccess: (data, _raw, signIn) => {
    _listed.value = { signIn, list: data } // the sign-in that asked, also when the answer is late
  },
  onResponse: async (response) =>
    response.status === 503 && (await saysNotConfigured(response))
      ? `fetchVoices returned 503 ${SPEECH_NOT_CONFIGURED_CODE}` // #23066
      : undefined,
  onError: (message, _err, signIn) => {
    logger.error('fetchVoices error:', message)
    if (signIn !== signInNow()) return // an earlier sign-in's failure is not the present one's
    failWith(message.endsWith(SPEECH_NOT_CONFIGURED_CODE) ? { key: 'voice.speechNotConfigured' } : { text: message })
  },
})

// GET active personality — useFetchEndpoint provides AbortController + race protection
const personalityEndpoint = useFetchEndpoint<PersonalityRaw, PersonalityRaw>({
  path: '/api/personality/active',
  label: 'fetchPersonalityVoice',
  pickData: (raw) => raw ?? null,
  onSuccess: (data) => {
    personalityVoiceId.value = data.voice_id ?? ''
    personalityVoiceIds.value = data.voice_ids ?? {}
  },
  onError: () => {
    personalityVoiceId.value = ''
    personalityVoiceIds.value = {}
  },
  onNoData: () => {
    personalityVoiceId.value = ''
    personalityVoiceIds.value = {}
  },
})

export function useVoiceProfiles() {
  const api = useApiClient()

  /** Outcome distinguishes a completed fetch from a failed/aborted one (#11802). */
  async function fetchVoices(): Promise<ApiResourceOutcome> {
    clearErrors()
    return voicesEndpoint.loadOutcome(undefined, signInNow())
  }

  function selectVoice(voiceId: string): void {
    selectedVoiceId.value = voiceId
    localStorage.setItem(STORAGE_KEY, voiceId)
    logger.debug('Voice selected:', voiceId)
  }

  async function createVoice(
    name: string,
    audioBlob: Blob,
    filename: string,
    consent: ConsentAttestation,
  ): Promise<boolean> {
    clearErrors()
    return wrap(async () => {
      const formData = new FormData()
      formData.append('name', name)
      formData.append('audio', audioBlob, filename)
      appendConsent(formData, consent)
      await api.post(`${getApiBase()}/voice/voices/create`, formData)
      await fetchVoices()
      return true
    }).catch((e: unknown) => {
      if (isHttpError(e) && e.status === 400 && e.code === VOICE_CONSENT_REQUIRED_CODE) {
        failWith({ key: VOICE_CONSENT_REQUIRED_KEY })
        return false
      }
      if (failedByProviderChoice(e)) return false // #23066
      logger.error('createVoice error:', e)
      failWith({ text: String(e) })
      return false
    })
  }

  async function deleteVoice(voiceId: string): Promise<boolean> {
    clearErrors()
    return wrap(async () => {
      await api.delete(`${getApiBase()}/voice/voices/${voiceId}`)
      if (selectedVoiceId.value === voiceId) {
        selectVoice('')
      }
      await fetchVoices()
      return true
    }).catch((e: unknown) => {
      if (isHttpError(e) && e.status === 409 && e.code === VOICE_IN_USE_CODE) {
        logger.info('deleteVoice refused, voice in use:', voiceId)
        failWith({ key: VOICE_IN_USE_KEY }) // the voice stays listed and selected; a later retry can succeed
        return false
      }
      if (failedByProviderChoice(e)) return false // #23066
      logger.error('deleteVoice error:', e)
      failWith({ text: String(e) })
      return false
    })
  }

  function setPersonalityVoice(voiceId: string): void {
    personalityVoiceId.value = voiceId
    logger.debug('Personality voice set:', voiceId || '(none)')
  }

  async function fetchPersonalityVoice(): Promise<void> {
    await personalityEndpoint.load()
  }

  return {
    voices,
    selectedVoiceId,
    personalityVoiceId,
    personalityVoiceIds,
    effectiveVoiceId,
    loading,
    error,
    errorKey,
    fetchVoices,
    selectVoice,
    createVoice,
    deleteVoice,
    setPersonalityVoice,
    fetchPersonalityVoice,
  }
}
