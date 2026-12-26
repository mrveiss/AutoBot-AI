// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Held-back content notices (#17820): rendered from source kind and reason, in every locale.

import { describe, it, expect, vi } from 'vitest'

import en from '@/i18n/locales/en.json'
import ar from '@/i18n/locales/ar.json'
import de from '@/i18n/locales/de.json'
import es from '@/i18n/locales/es.json'
import fa from '@/i18n/locales/fa.json'
import fr from '@/i18n/locales/fr.json'
import he from '@/i18n/locales/he.json'
import lv from '@/i18n/locales/lv.json'
import pl from '@/i18n/locales/pl.json'
import pt from '@/i18n/locales/pt.json'
import ur from '@/i18n/locales/ur.json'

vi.mock('@/i18n', () => ({
  default: {
    global: { t: (key: string, params?: { source?: string }) => (params ? `${key}|${params.source}` : key) },
  },
}))

import { CONTENT_SOURCE_KINDS, CONTENT_WITHHELD_REASONS, contentNoticeText } from '../contentNotice'
import { isNoticeType, storedMessageText } from '../attachmentNotice'

describe('content notices (#17820)', () => {
  it('names the source kind and the reason', () => {
    expect(contentNoticeText({ source_kind: 'web_title', reason: 'unchecked' })).toBe(
      'chat.contentNotice.unchecked|chat.contentNotice.source.web_title',
    )
  })

  it('reads an unknown or missing kind and reason as an outside source, flagged', () => {
    const fallback = 'chat.contentNotice.flagged|chat.contentNotice.source.unknown'
    expect(contentNoticeText({ source_kind: 'from_a_newer_backend', reason: 'new' })).toBe(fallback)
    expect(contentNoticeText(undefined)).toBe(fallback)
  })

  it('renders a stored notice from its metadata, not its English text, and leaves a reply alone', () => {
    const metadata = { source_kind: 'mcp', reason: 'flagged' }
    expect(storedMessageText({ messageType: 'content_notice', text: 'English', metadata })).toBe(
      'chat.contentNotice.flagged|chat.contentNotice.source.mcp',
    )
    expect(storedMessageText({ messageType: 'response', text: 'English', metadata })).toBe('English')
    expect(isNoticeType('content_notice')).toBe(true)
    expect(isNoticeType('response')).toBe(false)
  })

  it('every locale has its own wording for each kind and reason', () => {
    const others = { ar, de, es, fa, fr, he, lv, pl, pt, ur }
    for (const [code, locale] of Object.entries(others)) {
      for (const reason of CONTENT_WITHHELD_REASONS) {
        expect(locale.chat.contentNotice[reason], `${code} ${reason}`).toContain('{source}')
        expect(locale.chat.contentNotice[reason], `${code} ${reason}`).not.toBe(en.chat.contentNotice[reason])
      }
      for (const kind of CONTENT_SOURCE_KINDS) {
        expect(locale.chat.contentNotice.source[kind], `${code} ${kind}`).toBeTruthy()
        expect(locale.chat.contentNotice.source[kind], `${code} ${kind}`).not.toBe(en.chat.contentNotice.source[kind])
      }
    }
  })
})
