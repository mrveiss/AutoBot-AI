// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The refusals of speech that the choice of speech provider on the SLM causes (#23066).

/** The backend's code for it, in an HTTP refusal and in a socket error frame. */
export const SPEECH_NOT_CONFIGURED_CODE = 'voice.speech_not_configured'

/** The code for what the chosen provider does not do at all, such as keeping a voice, and the key shown for it. */
export const PROVIDER_CANNOT_CODE = 'voice.provider_cannot'
export const PROVIDER_CANNOT_KEY = 'voice.errors.providerCannot'

/** Whether *response* is that refusal. A body that cannot be read is not. */
export async function saysNotConfigured(response: Response): Promise<boolean> {
  try {
    return (await response.text()).includes(SPEECH_NOT_CONFIGURED_CODE)
  } catch {
    return false
  }
}
