// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** The speech terms panel (#20099): add, remove, the external provider, and a list that could not be read. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import SpeechTermsPanel from '../SpeechTermsPanel.vue'

const get = vi.fn()
const put = vi.fn()
vi.mock('@/utils/ApiClient', () => ({
  default: { get: (url: string) => get(url), put: (url: string, body: unknown) => put(url, body) },
}))

const LIMITS = { max_terms: 50, max_chars: 40 }

function serve(terms: string[], external = false): void {
  get.mockImplementation(async (url: string) =>
    url.endsWith('/speech-setup/status') ? { configured: true, external } : { terms, ...LIMITS },
  )
}

async function mountPanel() {
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const panel = mount(SpeechTermsPanel, { global: { plugins: [i18n] } })
  await flushPromises()
  return panel
}

beforeEach(() => {
  get.mockReset()
  put.mockReset()
  put.mockImplementation(async (_url: string, body: { terms: string[] }) => ({ terms: body.terms, ...LIMITS }))
})

describe('SpeechTermsPanel', () => {
  it('adds a term to the stored list', async () => {
    serve(['Aaa'])
    const panel = await mountPanel()
    await panel.find('input').setValue('  Bbb ')
    await panel.find('form').trigger('submit')
    await flushPromises()
    expect(put).toHaveBeenCalledWith(expect.stringMatching(/\/users\/me\/speech-terms$/), { terms: ['Aaa', 'Bbb'] })
    expect(panel.text()).toContain('Bbb')
  })

  it('removes a term', async () => {
    serve(['Aaa', 'Bbb'])
    const panel = await mountPanel()
    await panel.find('li button').trigger('click')
    await flushPromises()
    expect(put).toHaveBeenCalledWith(expect.any(String), { terms: ['Bbb'] })
  })

  it('says that an external provider does not get the terms, and only then', async () => {
    serve([], true)
    expect((await mountPanel()).find('[data-testid="speech-terms-not-sent"]').exists()).toBe(true)
    serve([], false)
    expect((await mountPanel()).find('[data-testid="speech-terms-not-sent"]').exists()).toBe(false)
  })

  it('saves nothing when the list could not be read', async () => {
    get.mockRejectedValue(new Error('down'))
    const panel = await mountPanel()
    await panel.find('input').setValue('Aaa')
    await panel.find('form').trigger('submit')
    await flushPromises()
    expect(put).not.toHaveBeenCalled()
    expect(panel.find('[role="alert"]').text()).toBe(en.speechTerms.loadFailed)
  })
})
