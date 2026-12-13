// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect } from 'vitest'
import { nextTick } from 'vue'
import i18n from '@/i18n'
import { setDocumentTitle } from '@/utils/documentTitle'

describe('setDocumentTitle (#23102)', () => {
  it('never leaves the raw app-name key in document.title once the messages load', async () => {
    i18n.global.setLocaleMessage('en', {})
    setDocumentTitle('Login')
    expect(document.title).toContain('common.appName')

    i18n.global.setLocaleMessage('en', { common: { appName: 'AutoBot' } })
    await nextTick()

    expect(document.title).toBe('Login - AutoBot')
    expect(document.title).not.toContain('common.appName')
  })
})
