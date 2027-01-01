// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17815: the sandbox file inspector in the SLM, with the shapes /sandbox/files/tree and /stats answer.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import { backendClient } from '@/testing/mockAutobotBackendClient'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

import SandboxFilesSettings from './SandboxFilesSettings.vue'

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const TREE = {
  path: '',
  tree: [
    { name: 'out', path: 'out', type: 'directory', children: [{ name: 'a.txt', path: 'out/a.txt', type: 'file' }] },
  ],
}
const STATS = { total_files: 1, total_directories: 1, total_size_mb: 0.5, max_file_size_mb: 50 }
let wrapper: VueWrapper

async function open() {
  wrapper = mount(SandboxFilesSettings, { global: { plugins: [i18n] } })
  await flushPromises()
}

describe('SandboxFilesSettings (#17815)', () => {
  beforeEach(() => {
    backendClient.get.mockImplementation(async (path: string) => (path.endsWith('/stats') ? STATS : TREE))
  })
  afterEach(() => wrapper.unmount())

  it('shows the tree and the figures, and opens a folder when it is chosen', async () => {
    await open()
    expect(backendClient.get).toHaveBeenCalledWith('/sandbox/files/tree')
    expect(backendClient.get).toHaveBeenCalledWith('/sandbox/files/stats')
    for (const text of ['out', '1 files', '1 dirs', '0.50 MB', 'max 50 MB']) expect(wrapper.text()).toContain(text)
    expect(wrapper.find('[data-node-type="directory"]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('a.txt')
    await wrapper.get('[role="treeitem"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.text()).toContain('a.txt')
  })

  it('says why the files could not be read, not that the sandbox is empty', async () => {
    backendClient.get.mockRejectedValue(HttpError.withDetail(403, 'Forbidden', 'no permission'))
    await open()
    await vi.waitFor(() => expect(wrapper.find('[data-testid="sandbox-failed"]').text()).toContain('no permission'))
    expect(wrapper.text()).not.toContain(en.settings.sandboxFiles.empty)

    await wrapper.get(`[aria-label="${en.settings.sandboxFiles.dismissError}"]`).trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="sandbox-failed"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain(en.settings.sandboxFiles.empty)
  })
})
