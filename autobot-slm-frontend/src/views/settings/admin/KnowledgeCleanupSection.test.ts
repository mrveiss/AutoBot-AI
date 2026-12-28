// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #22629 — the legacy credential store's vault import is only PROPOSED from the Data hygiene page.
 *
 * The button raises one approval-gate request (`POST .../vault-import-requests`, no body) and shows the
 * approval it created; a failure is shown, never swallowed. Nothing is copied by the page itself.
 * Transport is mocked with the shared `mockAutobotBackendClient` double, as DataHygieneView.test.ts does.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import KnowledgeCleanupSection from './KnowledgeCleanupSection.vue'
import { HttpError } from '@autobot/ui'
import { backendClient } from '@/testing/mockAutobotBackendClient'
import en from '@/locales/en.json'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

const EMPTY_SCAN = {
  scanned: 0,
  affected: 0,
  with_store_copy_count: 0,
  without_store_copy_count: 0,
  findings: [],
  unscannable_ids: [],
}

function defaultGet(url: string) {
  if (url === '/knowledge_base/connector_credentials/scan') return Promise.resolve(EMPTY_SCAN)
  if (url === '/knowledge/chroma/empty-collections') return Promise.resolve({ total: 0, empty: [], unreadable: [] })
  return Promise.reject(new Error(`unexpected GET ${url}`))
}

async function mountSettled(): Promise<VueWrapper> {
  const wrapper = mount(KnowledgeCleanupSection, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

function importButton(wrapper: VueWrapper) {
  return wrapper.get('[data-testid="knowledge-vault-import"]').get('button')
}

describe('KnowledgeCleanupSection vault import (#22629)', () => {
  beforeEach(() => {
    backendClient.get.mockReset()
    backendClient.post.mockReset()
    backendClient.get.mockImplementation(defaultGet)
  })

  it('proposes the import with one POST and names the approval it created', async () => {
    backendClient.post.mockResolvedValue({ approval_id: 'ap-7', status: 'pending', action: 'connector_vault_import' })
    const wrapper = await mountSettled()
    expect(backendClient.post).not.toHaveBeenCalled() // mounting proposes nothing

    await importButton(wrapper).trigger('click')
    await flushPromises()

    expect(backendClient.post).toHaveBeenCalledTimes(1)
    expect(backendClient.post.mock.calls[0][0]).toBe('/knowledge_base/connector_credentials/vault-import-requests')
    const section = wrapper.get('[data-testid="knowledge-vault-import"]')
    expect(section.text()).toContain('ap-7')
    expect(section.find('.text-autobot-success').exists()).toBe(true)
  })

  it('shows a failed proposal instead of swallowing it', async () => {
    backendClient.post.mockRejectedValue(new HttpError(403, 'Forbidden', { detail: 'admin only' }))
    const wrapper = await mountSettled()

    await importButton(wrapper).trigger('click')
    await flushPromises()

    const section = wrapper.get('[data-testid="knowledge-vault-import"]')
    expect(section.find('.text-autobot-error').exists()).toBe(true)
    expect(section.find('.text-autobot-success').exists()).toBe(false)
  })
})
