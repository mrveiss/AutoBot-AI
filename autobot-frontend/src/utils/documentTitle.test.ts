// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { afterEach, describe, it, expect } from 'vitest'
import { nextTick } from 'vue'
import i18n, { setActiveLocale } from '@/i18n'
import { setDocumentTitle } from '@/utils/documentTitle'

const original = JSON.parse(JSON.stringify(i18n.global.getLocaleMessage('en')))

const originalFr = JSON.parse(JSON.stringify(i18n.global.getLocaleMessage('fr')))

afterEach(() => {
  i18n.global.setLocaleMessage('en', original)
  i18n.global.setLocaleMessage('fr', originalFr)
  setActiveLocale('en')
})

describe('setDocumentTitle (#23102)', () => {
  it('re-renders the title when the active locale messages load, and again when they are reloaded', async () => {
    i18n.global.setLocaleMessage('en', {})
    setDocumentTitle('Login')
    expect(document.title).toContain('common.appName')

    i18n.global.setLocaleMessage('en', { common: { appName: 'AutoBot' } })
    await nextTick()
    expect(document.title).toBe('Login - AutoBot')

    i18n.global.setLocaleMessage('en', { common: { appName: 'Renamed' } })
    await nextTick()
    expect(document.title).toBe('Login - Renamed')
  })

  it('updates when the fallback locale loads after the active locale lacks the key', async () => {
    i18n.global.setLocaleMessage('en', {})
    i18n.global.setLocaleMessage('fr', { common: {} })
    setActiveLocale('fr')
    setDocumentTitle('Login')
    expect(document.title).toContain('common.appName')

    i18n.global.setLocaleMessage('en', { common: { appName: 'AutoBot' } })
    await nextTick()
    expect(document.title).toBe('Login - AutoBot')
  })
})
