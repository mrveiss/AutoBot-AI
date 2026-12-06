// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #22349: the Files tab's preview pane -- open, close, type detection, download and the error path.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

const browser = {
  previewFile: ref<unknown>(null),
  fetchPreview: vi.fn(),
  cancelPreview: vi.fn(),
}
const showToast = vi.fn()
const saveUrl = vi.fn()
const log = vi.fn()

vi.mock('@/composables/useToast', () => ({ useToast: () => ({ showToast }) }))
vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  saveUrl: (...args: unknown[]) => saveUrl(...args),
}))
vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (k: string) => k }),
}))

import { useFileBrowserPreview } from '../file-browser/useFileBrowserPreview'

const file = (name = 'a.png') => ({ name, path: `/${name}`, is_dir: false, size: 7 }) as never
const make = () => useFileBrowserPreview(browser as never, log)

describe('useFileBrowserPreview (#22349)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    browser.fetchPreview.mockResolvedValue(true)
    browser.previewFile.value = null
  })

  it('starts closed', () => {
    expect(make().showPreview.value).toBe(false)
  })

  it('viewing opens the preview and logs the detected type and size', async () => {
    const p = make()
    await p.viewFile(file())
    expect(browser.fetchPreview).toHaveBeenCalledWith(file(), expect.any(Function))
    expect(p.showPreview.value).toBe(true)
    expect(log).toHaveBeenCalledWith('view', '/a.png', {
      fileName: 'a.png', fileType: 'fileBrowser.fileType.png', size: 7,
    })
  })

  it('the type passed to the fetch resolves known, unknown and extensionless names', async () => {
    await make().viewFile(file())
    const typeOf = browser.fetchPreview.mock.calls[0][1] as (n: string) => string
    expect(typeOf('x.pdf')).toBe('fileBrowser.fileType.pdf')
    expect(typeOf('x.zzz')).toBe('fileBrowser.fileType.extension')
    expect(typeOf('README')).toBe('fileBrowser.fileType.unknown')
  })

  it('a superseded request opens nothing and logs nothing', async () => {
    browser.fetchPreview.mockResolvedValueOnce(false)
    const p = make()
    await p.viewFile(file())
    expect(p.showPreview.value).toBe(false)
    expect(log).not.toHaveBeenCalled()
  })

  it('a failed request toasts the error key and stays closed', async () => {
    browser.fetchPreview.mockRejectedValueOnce(new Error('boom'))
    const p = make()
    await p.viewFile(file())
    expect(showToast).toHaveBeenCalledWith('fileBrowser.browser.errorLoadingPreview', 'error')
    expect(p.showPreview.value).toBe(false)
    expect(log).not.toHaveBeenCalled()
  })

  it('closing cancels the request, hides the pane and clears the preview', async () => {
    const p = make()
    await p.viewFile(file())
    browser.previewFile.value = { name: 'a.png' }
    p.closePreview()
    expect(browser.cancelPreview).toHaveBeenCalledTimes(1)
    expect(p.showPreview.value).toBe(false)
    expect(browser.previewFile.value).toBeNull()
  })

  it('download saves the url under the file name, and does nothing without a url', () => {
    const p = make()
    p.downloadPreviewFile({ name: 'a.png', url: '/u/a.png' })
    expect(saveUrl).toHaveBeenCalledWith('/u/a.png', 'a.png')
    saveUrl.mockClear()
    p.downloadPreviewFile({ name: 'a.png', url: '' })
    expect(saveUrl).not.toHaveBeenCalled()
  })
})
