// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** Where a model's licence is accepted, or a provider's key is created (#23921). */
export const KEY_SOURCE_LINKS = {
  /** The model the speech worker runs; its role's `tts_model_id` names the same one. */
  ttsModel: 'https://huggingface.co/kyutai/pocket-tts',
  openai: 'https://platform.openai.com/api-keys',
  anthropic: 'https://console.anthropic.com/',
} as const
