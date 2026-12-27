// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** #23678: a completed recording says which time ranges had no recognised speech. */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import type { UploadFileItem } from '@/composables/knowledge/useKnowledgeUploadFiles'
import KnowledgeUploadFileItem from './KnowledgeUploadFileItem.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

function render(noSpeech: string | null, stored: Partial<UploadFileItem> = {}) {
  const item: UploadFileItem = {
    id: 'f1', file: new File(['x'], 'talk.mp3'), suggestedCategory: null, preview: null,
    previewAvailable: false, previewTruncated: false, fullContentLength: null,
    status: 'completed', progress: 100, errorMessage: null, noSpeech, storedNote: null, ...stored,
  }
  return mount(KnowledgeUploadFileItem, {
    props: { item, expanded: false },
    global: { plugins: [i18n], stubs: { BaseBadge: true, BaseButton: true, BaseProgress: true, Icon: true } },
  })
}

describe('KnowledgeUploadFileItem', () => {
  it('shows the time ranges without recognised speech', () => {
    expect(render('12:30-13:00').find('.file-no-speech').text()).toContain('No speech recognised in: 12:30-13:00')
  })

  it('shows no notice when nothing is missing', () => {
    expect(render(null).find('.file-no-speech').exists()).toBe(false)
  })

  it('shows the ranges of a recording that is stored only in part as well (#24026)', () => {
    const row = render('12:30-13:00', { status: 'partial', storedNote: 'Only a part of it is stored.' })
    expect(row.find('.file-no-speech').text()).toContain('12:30-13:00')
  })

  it('still says that a part is stored when the next try fails (#24026)', () => {
    const row = render(null, { status: 'failed', errorMessage: 'Timed out', storedNote: 'Only a part of it is stored.' })
    expect(row.find('.file-stored-note').text()).toBe('Only a part of it is stored.')
    expect(row.find('.file-status.error').text()).toBe('Timed out')
  })

  it.each(['partial', 'completed'] as const)('says why a %s file is not simply uploaded (#24026)', (status) => {
    const row = render(null, { status, storedNote: 'Only a part of it is stored.' })
    expect(row.find('.file-stored-note').text()).toBe('Only a part of it is stored.')
    expect(row.find('.file-status.success').exists()).toBe(false)
  })
})
