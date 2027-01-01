// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Which secret names the main backend looks for, by the role that needs them. Names only: a value is entered on the
 * Secrets page and never passes through this console (#22630, moved here by #17813).
 */
import { ANTHROPIC_KEYS_URL, OPENAI_KEYS_URL, VOICE_MODEL_LICENCE_LINK } from '@/constants/modelLinks'

export interface ProviderKey {
  name: string
  required: boolean
  descriptionKey: string
  sourceUrl: string
}

function key(name: string, required: boolean, description: string, sourceUrl: string): ProviderKey {
  return { name, required, descriptionKey: `settings.providerKeys.${description}`, sourceUrl }
}

export const PROVIDER_KEY_ROLES: Array<{ id: string; nameKey: string; keys: ProviderKey[] }> = [
  {
    id: 'tts-worker',
    nameKey: 'settings.providerKeys.roleTtsWorker',
    keys: [key('HF_TOKEN', true, 'hfDescription', VOICE_MODEL_LICENCE_LINK)],
  },
  {
    id: 'ai-stack',
    nameKey: 'settings.providerKeys.roleAiStack',
    keys: [
      key('OPENAI_API_KEY', false, 'openaiDescription', OPENAI_KEYS_URL), // pragma: allowlist secret
      key('ANTHROPIC_API_KEY', false, 'anthropicDescription', ANTHROPIC_KEYS_URL), // pragma: allowlist secret
    ],
  },
]
