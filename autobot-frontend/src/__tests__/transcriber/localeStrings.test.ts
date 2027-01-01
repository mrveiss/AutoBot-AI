// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** Status badges start with a capital, and the voice conversation has its words in every locale (#22861). */
import { describe, it, expect } from 'vitest'
import { failureKey, KNOWLEDGE_BASE_REASON_KEYS, STAGE_KEYS } from '@/composables/transcriber/failureReason'

const locales = import.meta.glob<{ default: Record<string, unknown> }>('@/i18n/locales/*.json', { eager: true })

function at(messages: unknown, key: string): string | undefined {
  return key.split('.').reduce<unknown>((node, part) => (node as Record<string, unknown> | undefined)?.[part], messages) as
    | string
    | undefined
}

const VOICE_KEYS = [
  'realtimeWebrtc', 'hintTapToSpeak', 'hintProcessing', 'micRequired', 'micUnavailable', 'fullDuplex', 'handsFree',
  'walkieTalkie',
  ...[
    'browserUnsupported', 'connecting', 'connectionFailed', 'fullDuplexInitFailed', 'handsFreeInitFailed',
    'isolationRequired', 'listening', 'micDenied', 'micInitFailed', 'ready', 'realtimeReady', 'sendFailed',
    'serverError', 'sessionLimit', 'speaking', 'speakingInterrupt', 'speechError', 'transcriptionFailed',
  ].map((key) => `session.${key}`),
].map((key) => `chat.voice.${key}`)

describe.each(Object.entries(locales))('%s', (_path, module) => {
  const messages = module.default

  it('has every string the voice conversation asks for', () => {
    expect(VOICE_KEYS.filter((key) => !at(messages, key))).toEqual([])
  })

  it('words every failure it knows, and the general one', () => {
    const keys = [
      ...Object.values(STAGE_KEYS), ...Object.values(KNOWLEDGE_BASE_REASON_KEYS),
      'transcriber.view.failed', 'transcriber.ai.failed', 'transcriber.ai.cutOff', 'transcriber.ai.budgetReached',
    ]
    expect(keys.filter((key) => !at(messages, key))).toEqual([])
  })

  it.each(['pending', 'processing', 'complete', 'error'])('starts the %s status with a capital', (status) => {
    const text = at(messages, `transcriber.project.status.${status}`)!
    expect(text[0]).toBe(text[0].toLocaleUpperCase())
  })
})

describe('failureKey', () => {
  const [similar] = Object.keys(KNOWLEDGE_BASE_REASON_KEYS)

  it.each(Object.entries(STAGE_KEYS))('words the stage %s whatever its reason says', (stage, key) => {
    expect(failureKey({ failure_stage: stage, failure_reason: 'server words' })).toBe(key)
  })

  it.each(['ValueError', 'constructor', '', null])('gives the general message for the unknown stage %o', (stage) => {
    expect(failureKey({ failure_stage: stage, failure_reason: similar })).toBe('transcriber.view.failed')
  })

  it('tells a near-duplicate apart within the knowledge base stage', () => {
    expect(failureKey({ failure_stage: 'KnowledgeBase', failure_reason: similar })).toBe('transcriber.kbPush.similarKept')
  })
})
