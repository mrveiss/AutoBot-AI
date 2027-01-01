// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Tests for TaskWorkspacesPanel.vue (#20976): the list, the empty and failed states, and the
// confirmed, cancelled and failed removal. The client and the dialog are stood in.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const mockGet = vi.fn()
const mockDelete = vi.fn()
const mockConfirm = vi.fn()

// Plain functions in the factories: the config resets mocks between tests.
vi.mock('@/utils/ApiClient', () => ({
  default: {
    call: (method: 'get' | 'delete', path: string, init?: { path: { task_id: string } }) =>
      ({ get: () => mockGet(path), delete: () => mockDelete(path, init?.path) })[method](),
  },
}))
vi.mock('@/composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({ confirm: (options: unknown) => mockConfirm(options) }),
}))

import TaskWorkspacesPanel from '../TaskWorkspacesPanel.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const copy = en.admin.sandbox.workspaces

const workspace = {
  task_id: 'task-7',
  container_id: 'c-7',
  volume_name: 'v-7',
  image: 'alpine:3.18',
  created_at: 1_800_000_000,
  last_active: 1_800_000_600,
  checkpoint_tags: ['before-refactor'],
}

const stats = (workspaces: unknown[]) => ({
  active_count: workspaces.length,
  max_workspaces: 20,
  idle_expiry_seconds: 14400,
  disk_quota_mb: 2048,
  disk_quota_enabled: false,
  workspaces,
})

let wrapper: VueWrapper | null = null

async function mountPanel(): Promise<VueWrapper> {
  wrapper = mount(TaskWorkspacesPanel, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

async function click(view: VueWrapper, label: string): Promise<void> {
  await view.findAll('button').find((b) => b.text() === label)!.trigger('click')
  await flushPromises()
}

describe('TaskWorkspacesPanel.vue', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  afterEach(() => {
    wrapper?.unmount()
    wrapper = null
  })

  it('lists the workspaces and their limits', async () => {
    mockGet.mockResolvedValue(stats([workspace]))
    const view = await mountPanel()

    expect(mockGet).toHaveBeenCalledWith('/api/workspace/stats')
    expect(view.text()).toContain('task-7')
    expect(view.text()).toContain('before-refactor')
    expect(view.text()).toContain('1 of 20')
    expect(view.text()).toContain(copy.diskOff)
  })

  it('says plainly that having no workspace is normal', async () => {
    mockGet.mockResolvedValue(stats([]))
    const view = await mountPanel()

    expect(view.text()).toContain(copy.emptyTitle)
    expect(view.text()).toContain(copy.emptyBody)
    expect(view.text()).not.toContain(copy.failed)
  })

  it('shows a failure with retry, and retries', async () => {
    mockGet.mockRejectedValueOnce(new HttpError(500)).mockResolvedValueOnce(stats([workspace]))
    const view = await mountPanel()

    expect(view.text()).toContain(copy.failed)
    await click(view, en.common.retry)

    expect(view.text()).toContain('task-7')
    expect(view.text()).not.toContain(copy.failed)
  })

  it('names the workspace when asking, and removes it once confirmed', async () => {
    mockGet.mockResolvedValueOnce(stats([workspace])).mockResolvedValueOnce(stats([]))
    mockConfirm.mockResolvedValue(true)
    mockDelete.mockResolvedValue({})
    const view = await mountPanel()

    await click(view, copy.remove)

    expect(mockConfirm.mock.calls[0][0].message).toContain('task-7')
    expect(mockDelete).toHaveBeenCalledWith('/api/workspace/tasks/{task_id}', { task_id: 'task-7' })
    expect(view.text()).toContain(copy.emptyTitle)
  })

  it('removes nothing when the confirmation is cancelled', async () => {
    mockGet.mockResolvedValue(stats([workspace]))
    mockConfirm.mockResolvedValue(false)
    const view = await mountPanel()

    await click(view, copy.remove)

    expect(mockDelete).not.toHaveBeenCalled()
    expect(view.text()).toContain('task-7')
  })

  it('keeps the row and says so when the removal fails', async () => {
    mockGet.mockResolvedValue(stats([workspace]))
    mockConfirm.mockResolvedValue(true)
    mockDelete.mockRejectedValue(new HttpError(503))
    const view = await mountPanel()

    await click(view, copy.remove)

    expect(view.text()).toContain(copy.removeFailed.replace('{task}', 'task-7'))
    expect(view.findAll('button').some((b) => b.text() === copy.remove)).toBe(true)
  })
})
