// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import FileBrowserTool from './FileBrowserTool.vue'
import en from '@/locales/en.json'

/** The browser opens on a root the API serves, never a literal home directory (#22149). */

const api = vi.hoisted(() => ({
  listFiles: vi.fn(),
  readFile: vi.fn(),
}))

const roots = vi.hoisted(() => ({ listFileRoots: vi.fn() }))

// adminFileDownload builds its backend client when it is imported, so the mock serves that factory too.
vi.mock('@/composables/useAutobotApi', () => ({
  useAutobotApi: () => api,
  createAutobotBackendClient: () => ({ rawRequest: vi.fn() }),
}))
vi.mock('@/composables/useAdminFileRoots', () => ({ useAdminFileRoots: () => roots }))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

describe('FileBrowserTool start directory', () => {
  beforeEach(() => {
    roots.listFileRoots.mockReset()
    api.listFiles.mockReset()
    api.listFiles.mockResolvedValue([])
  })

  it('lists the first root the API serves', async () => {
    roots.listFileRoots.mockResolvedValue(['/served/base', '/served/logs'])
    mount(FileBrowserTool, { global: { plugins: [i18n] } })
    await flushPromises()
    expect(api.listFiles).toHaveBeenCalledTimes(1)
    expect(api.listFiles).toHaveBeenCalledWith('/served/base')
  })

  it('lists nothing and shows the error when the roots cannot be loaded', async () => {
    roots.listFileRoots.mockRejectedValue(new Error('roots down'))
    const wrapper = mount(FileBrowserTool, { global: { plugins: [i18n] } })
    await flushPromises()
    expect(api.listFiles).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('roots down')
  })

  it('asks for the roots again on Refresh after they failed to load', async () => {
    roots.listFileRoots.mockRejectedValueOnce(new Error('roots down')).mockResolvedValue(['/served/base'])
    const wrapper = mount(FileBrowserTool, { global: { plugins: [i18n] } })
    await flushPromises()
    await wrapper.get(`button[title="${en.tools.admin.fileBrowserTool.refresh}"]`).trigger('click')
    await flushPromises()
    expect(api.listFiles).toHaveBeenCalledWith('/served/base')
    expect(wrapper.text()).not.toContain('roots down')
  })
})
