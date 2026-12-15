// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #23171: the release notes render as escaped text, and only when there are notes. */

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import ReleaseNotesPanel from './ReleaseNotesPanel.vue'
import en from '@/locales/en.json'

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

function render(props: { releaseVersion?: string | null; releaseNotes?: string | null }) {
  return mount(ReleaseNotesPanel, { props, global: { plugins: [i18n] } })
}

describe('ReleaseNotesPanel', () => {
  it('shows the version and the notes', () => {
    const wrapper = render({ releaseVersion: '0.11.0', releaseNotes: '## [v0.11.0]\n- a fix' })
    expect(wrapper.text()).toContain('Release notes for 0.11.0')
    expect(wrapper.get('[data-test="release-notes-body"]').text()).toContain('- a fix')
  })

  it('renders markup in the notes as text, never as elements', () => {
    const wrapper = render({ releaseVersion: '0.11.0', releaseNotes: '<img src=x onerror=alert(1)><b>bold</b>' })
    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.find('b').exists()).toBe(false)
    expect(wrapper.get('[data-test="release-notes-body"]').text()).toContain('<img src=x')
  })

  it('shows nothing when there are no notes', () => {
    const wrapper = render({ releaseVersion: null, releaseNotes: null })
    expect(wrapper.find('[data-test="release-notes"]').exists()).toBe(false)
  })
})
