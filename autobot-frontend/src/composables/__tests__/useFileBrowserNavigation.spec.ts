// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #22349: the Files tab's location, view mode and tree handling.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'
import { useFileBrowserNavigation } from '../file-browser/useFileBrowserNavigation'

const browser = {
  directoryTree: ref<Record<string, unknown>[]>([]),
  fetchFiles: vi.fn(),
  fetchTree: vi.fn(),
}
const log = vi.fn()
const make = () => useFileBrowserNavigation(browser as never, log)
const dir = (path: string, over: Record<string, unknown> = {}) =>
  ({ name: path, path, is_dir: true, expanded: false, ...over }) as never

describe('useFileBrowserNavigation (#22349)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    browser.fetchFiles.mockResolvedValue(undefined)
    browser.fetchTree.mockResolvedValue(undefined)
    browser.directoryTree.value = []
  })

  it('starts at the root in the list view with nothing selected', () => {
    const nav = make()
    expect([nav.currentPath.value, nav.selectedPath.value, nav.viewMode.value]).toEqual(['/', '', 'list'])
  })

  it('navigating moves and selects the path, loads it and logs from and to', async () => {
    const nav = make()
    nav.navigateToPath('/docs')
    expect([nav.currentPath.value, nav.selectedPath.value]).toEqual(['/docs', '/docs'])
    await vi.waitFor(() => expect(browser.fetchFiles).toHaveBeenCalledWith('/docs'))
    expect(log).toHaveBeenCalledWith('navigate', '/docs', { fromPath: '/', toPath: '/docs' })
    expect(browser.fetchTree).not.toHaveBeenCalled()
  })

  it('refreshing in the tree view reloads the tree after the files', async () => {
    const nav = make()
    nav.toggleView()
    browser.fetchTree.mockClear()
    await nav.refreshFiles()
    expect(browser.fetchFiles).toHaveBeenCalledWith('/')
    expect(browser.fetchTree).toHaveBeenCalledTimes(1)
  })

  it('a failed file load does not throw out of refresh', async () => {
    browser.fetchFiles.mockRejectedValueOnce(new Error('boom'))
    await expect(make().refreshFiles()).resolves.not.toThrow()
  })

  it('toggling the view flips list and tree and loads the tree only on entering it', () => {
    const nav = make()
    nav.toggleView()
    expect(nav.viewMode.value).toBe('tree')
    expect(browser.fetchTree).toHaveBeenCalledTimes(1)
    nav.toggleView()
    expect(nav.viewMode.value).toBe('list')
    expect(browser.fetchTree).toHaveBeenCalledTimes(1)
  })

  it('toggling a folder node flips it and navigates into it', async () => {
    const nav = make()
    const node = dir('/d')
    nav.toggleNode(node)
    expect((node as { expanded: boolean }).expanded).toBe(true)
    expect(nav.currentPath.value).toBe('/d')
    await vi.waitFor(() => expect(browser.fetchFiles).toHaveBeenCalledWith('/d'))
  })

  it('toggling a plain file does nothing', () => {
    const nav = make()
    nav.toggleNode(dir('/a.txt', { is_dir: false }))
    expect([nav.currentPath.value, nav.selectedPath.value]).toEqual(['/', ''])
    expect(log).not.toHaveBeenCalled()
  })

  it('expand all and collapse all reach nested folders and skip files', () => {
    const file = dir('/d/f', { is_dir: false })
    browser.directoryTree.value = [dir('/d', { children: [dir('/d/e'), file] })]
    const nav = make()
    nav.expandAll()
    const [top] = browser.directoryTree.value as unknown as { expanded: boolean; children: { expanded: boolean }[] }[]
    expect([top.expanded, top.children[0].expanded]).toEqual([true, true])
    expect((file as { expanded: boolean }).expanded).toBe(false)
    nav.collapseAll()
    expect([top.expanded, top.children[0].expanded]).toEqual([false, false])
  })
})
