// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24451: the file browser draws its icons and its empty state with the kit's components.

import { describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { EmptyState, ICONS } from '@autobot/ui'
import FileBrowserTool from './FileBrowserTool.vue'
import en from '@/locales/en.json'

const api = vi.hoisted(() => ({ listFiles: vi.fn(), readFile: vi.fn() }))

vi.mock('@/composables/useAutobotApi', () => ({
  useAutobotApi: () => api,
  createAutobotBackendClient: () => ({ rawRequest: vi.fn() }),
}))
vi.mock('@/composables/useAdminFileRoots', () => ({
  useAdminFileRoots: () => ({ listFileRoots: async () => ['/served'] }),
}))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const entry = (name: string, type = 'file') => ({ name, type, size: 1, modified: '', permissions: '' })

async function page(entries: ReturnType<typeof entry>[]) {
  api.listFiles.mockResolvedValue(entries)
  const wrapper = mount(FileBrowserTool, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('FileBrowserTool icons (#24451)', () => {
  it('draws each entry with the shared icon of its kind', async () => {
    const names = ['a.py', 'b.json', 'c.png', 'd.txt']
    const wrapper = await page([entry('dir', 'directory'), ...names.map((name) => entry(name))])
    const drawn = wrapper.findAll('tbody tr').map((row) => row.get('svg.icon path').attributes('d'))
    expect(drawn).toEqual([ICONS.folder, ICONS.code, ICONS.book, ICONS.image, ICONS.file])
  })

  it('names the button that closes the file viewer', async () => {
    api.readFile.mockResolvedValue('text')
    const wrapper = await page([entry('a.txt')])
    await wrapper.get('tbody tr').trigger('dblclick')
    await flushPromises()
    const close = wrapper.get(`button[title="${en.deploymentLogViewer.close}"]`)
    expect(close.get('svg.icon path').attributes('d')).toBe(ICONS.times)
  })
})

describe('FileBrowserTool empty state (#24451)', () => {
  it("shows the kit's EmptyState for an empty directory", async () => {
    const empty = (await page([])).getComponent(EmptyState)
    expect(empty.get('svg.icon').classes()).toContain('icon-2xl')
    expect(empty.get('svg.icon path').attributes('d')).toBe(ICONS.folder)
    expect(empty.text()).toContain(en.tools.admin.fileBrowserTool.emptyDirectory)
  })

  it('shows none while the directory has entries', async () => {
    expect((await page([entry('a.txt')])).findComponent(EmptyState).exists()).toBe(false)
  })
})
