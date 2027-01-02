// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** The card naming the selected code source (#1713), split out of the page in #24509. */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import type { CodeSource } from '@/types/analytics'
import CodebaseProjectHeader from '../CodebaseProjectHeader.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

const card = (source: Partial<CodeSource>, projectLabel?: string) =>
  mount(CodebaseProjectHeader, {
    props: { source: source as CodeSource, projectLabel },
    global: { plugins: [i18n], stubs: { Icon: true } },
  })

describe('CodebaseProjectHeader', () => {
  it('names the source, its repository, branch, status and project', () => {
    const text = card({ name: 'Atlas', repo: 'org/atlas', branch: 'main', status: 'ready' }, 'Maps').text()
    for (const part of ['Atlas', 'org/atlas', 'main', 'ready', 'Maps']) expect(text).toContain(part)
  })

  it('says the status is unknown and shows no project when there is none', () => {
    const wrapper = card({ name: 'Atlas' })
    expect(wrapper.find('.project-meta-item').classes()).toContain('status-unknown')
    expect(wrapper.text()).toContain(en.analytics.codebase.shared.statusUnknown)
    expect(wrapper.find('.project-header-llc-label').exists()).toBe(false)
  })
})
