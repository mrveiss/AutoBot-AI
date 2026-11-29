// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #20711: the version panel lists versions, diffs two and restores behind a confirmation. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const { mockCall, confirm, user } = vi.hoisted(() => ({
  mockCall: vi.fn(),
  confirm: vi.fn(),
  user: { isAdmin: true },
}))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => user }))
vi.mock('@/utils/ApiClient', () => ({ default: { call: mockCall } }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: vi.fn(), error: vi.fn(), warn: vi.fn(), info: vi.fn() }),
}))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm }) }))

import WorkflowVersionHistory from '../WorkflowVersionHistory.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const LIST = {
  total: 2,
  restorable: true,
  versions: [
    { workflow_id: 'wf1', version: 2, created_at: '2026-01-02T00:00:00Z', notes: 'restored from version 1' },
    { workflow_id: 'wf1', version: 1, created_at: '2026-01-01T00:00:00Z', notes: '' },
  ],
}

async function mountPanel() {
  const w = mount(WorkflowVersionHistory, {
    props: { workflows: [{ workflow_id: 'wf1', name: 'Deploy' }] },
    global: { plugins: [i18n] },
  })
  await w.find('select').setValue('wf1')
  await flushPromises()
  return w
}

describe('WorkflowVersionHistory', () => {
  beforeEach(() => {
    mockCall.mockReset()
    confirm.mockReset()
    user.isAdmin = true
  })

  it('lists the versions of the chosen workflow', async () => {
    mockCall.mockResolvedValue(LIST)
    const w = await mountPanel()
    expect(w.findAll('li[data-test="version-row"]')).toHaveLength(2)
    expect(w.text()).toContain('Version 2')
    expect(w.text()).toContain('restored from version 1')
  })

  it('diffs the two picked versions, older first', async () => {
    mockCall.mockResolvedValueOnce(LIST).mockResolvedValueOnce({
      from_version: 1,
      to_version: 2,
      added: [{ description: 'new step' }],
      removed: [],
      modified: [],
      changed_fields: { name: { from: 'a', to: 'b' } },
    })
    const w = await mountPanel()
    const boxes = w.findAll('input[type="checkbox"]')
    await boxes[0].setValue(true)
    await boxes[1].setValue(true)
    await w.findAll('button').find((b) => b.text() === 'Compare selected')!.trigger('click')
    await flushPromises()
    expect(mockCall).toHaveBeenLastCalledWith(
      'get',
      '/api/workflow-automation/workflow_versions/{workflow_id}/diff',
      { path: { workflow_id: 'wf1' }, query: { from_version: 1, to_version: 2 } },
    )
    expect(w.find('[data-test="added"]').text()).toContain('new step')
    expect(w.find('[data-test="changed-fields"]').text()).toContain('name')
  })

  it('restores only after confirmation and reloads the list', async () => {
    mockCall.mockResolvedValue(LIST)
    confirm.mockResolvedValue(false)
    const w = await mountPanel()
    const restore = () => w.findAll('button').find((b) => b.text() === 'Restore')!.trigger('click')
    await restore()
    await flushPromises()
    expect(mockCall).toHaveBeenCalledTimes(1)

    confirm.mockResolvedValue(true)
    mockCall.mockResolvedValueOnce({ new_version: 3, restored_from: 2 }).mockResolvedValue(LIST)
    await restore()
    await flushPromises()
    expect(mockCall.mock.calls[1][0]).toBe('post')
    expect(w.emitted('restored')?.[0]).toEqual([{ workflowId: 'wf1', version: 3 }])
  })

  it('shows the translated message for a 409 on a running workflow', async () => {
    mockCall.mockResolvedValueOnce(LIST).mockRejectedValueOnce(
      new HttpError(409, 'Conflict', { detail: { code: 'WORKFLOW_RESTORE_RUNNING', message: 'any text' } }),
    )
    confirm.mockResolvedValue(true)
    const w = await mountPanel()
    await w.findAll('button').find((b) => b.text() === 'Restore')!.trigger('click')
    await flushPromises()
    expect(w.find('[role="alert"]').text()).toBe(en.workflow.versions.errors.running)
    expect(w.find('[data-test="restore-hint"]').text()).toBe(en.workflow.versions.restoreBlocked)
    expect(w.findAll('button').find((b) => b.text() === 'Restore')!.attributes('disabled')).toBeDefined()
  })

  it('says the restore succeeded when only the follow-up reload failed', async () => {
    mockCall.mockResolvedValue(LIST)
    confirm.mockResolvedValue(true)
    const w = await mountPanel()
    mockCall
      .mockResolvedValueOnce({ new_version: 3, restored_from: 2 })
      .mockRejectedValueOnce(new HttpError(500, '', null))
    await w.findAll('button').find((b) => b.text() === 'Restore')!.trigger('click')
    await flushPromises()
    const msg = en.workflow.versions.restoredReloadFailed.replace('{version}', '3')
    expect(w.find('[data-test="restore-status"]').text()).toBe(msg)
    expect(w.find('[data-test="restore-reload-failed"]').text()).toBe(msg)
    expect(w.find('[role="alert"]').exists()).toBe(false)
    expect(w.text()).not.toContain(en.workflow.versions.errors.generic)
  })

  async function restoreWithFailedReload() {
    mockCall.mockResolvedValue(LIST)
    confirm.mockResolvedValue(true)
    const w = await mountPanel()
    mockCall
      .mockResolvedValueOnce({ new_version: 3, restored_from: 2 })
      .mockRejectedValueOnce(new HttpError(500, '', null))
    await w.findAll('button').find((b) => b.text() === 'Restore')!.trigger('click')
    await flushPromises()
    return w
  }

  it('reloads the history from the retry button after a failed refresh', async () => {
    const w = await restoreWithFailedReload()
    mockCall.mockResolvedValueOnce(LIST)
    await w.find('[data-test="reload-history"]').trigger('click')
    await flushPromises()
    expect(w.findAll('li[data-test="version-row"]')).toHaveLength(2)
    expect(w.find('[data-test="restore-reload-failed"]').exists()).toBe(false)
    expect(w.find('[data-test="reload-history"]').exists()).toBe(false)
  })

  it('keeps the reload-failed message when the retry fails too', async () => {
    const w = await restoreWithFailedReload()
    mockCall.mockRejectedValueOnce(new HttpError(500, '', null))
    await w.find('[data-test="reload-history"]').trigger('click')
    await flushPromises()
    const msg = en.workflow.versions.restoredReloadFailed.replace('{version}', '3')
    expect(w.find('[data-test="restore-reload-failed"]').text()).toBe(msg)
    expect(w.find('[data-test="reload-history"]').exists()).toBe(true)
  })

  it('announces a successful restore in a polite live region', async () => {
    mockCall.mockResolvedValue(LIST)
    confirm.mockResolvedValue(true)
    const w = await mountPanel()
    mockCall.mockResolvedValueOnce({ new_version: 3, restored_from: 2 }).mockResolvedValue(LIST)
    await w.findAll('button').find((b) => b.text() === 'Restore')!.trigger('click')
    await flushPromises()
    const live = w.find('[data-test="restore-status"]')
    expect(live.attributes('aria-live')).toBe('polite')
    expect(live.text()).toBe('Restored as version 3.')
  })

  it('disables Restore with a hint once the workflow has run', async () => {
    mockCall.mockResolvedValue({ ...LIST, restorable: false })
    const w = await mountPanel()
    const buttons = w.findAll('button').filter((b) => b.text() === 'Restore')
    expect(buttons).toHaveLength(2)
    expect(buttons.every((b) => b.attributes('disabled') !== undefined)).toBe(true)
    expect(w.find('[data-test="restore-hint"]').text()).toBe(en.workflow.versions.restoreBlocked)
  })

  it('hides Restore from a user without command permission', async () => {
    user.isAdmin = false
    mockCall.mockResolvedValue(LIST)
    const w = await mountPanel()
    expect(w.findAll('button').some((b) => b.text() === 'Restore')).toBe(false)
    expect(w.findAll('li[data-test="version-row"]')).toHaveLength(2)
  })
})
