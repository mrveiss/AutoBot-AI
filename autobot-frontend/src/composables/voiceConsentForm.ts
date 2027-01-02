// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0

/** The consent fields a cloning request carries (#23316): the same for a stored profile and a one-off try. */
import type { ConsentAttestation } from '@/composables/useVoiceProfiles'

export function appendConsent(form: FormData, consent: ConsentAttestation): void {
  form.append('consent_self', consent.self ? 'true' : 'false')
  if (!consent.self) form.append('consent_speaker', consent.speaker)
}
