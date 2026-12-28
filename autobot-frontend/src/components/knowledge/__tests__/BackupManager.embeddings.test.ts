// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24132: the backup page says how many facts have their embedding in the file, after a backup and before a restore.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseAlert } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), rawRequest: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: api }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api' }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import BackupManager from '../BackupManager.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const COMPLETE = en.knowledge.backup.embeddingsComplete
const MISSING = '2 of 3 facts have their embedding in the file.'

let wrapper: ReturnType<typeof mount>

async function mountView(answer: Record<string, unknown>) {
  api.get.mockResolvedValue({ backups: [{ filename: 'b1', size: 3, created_at: '2026-01-01T00:00:00Z' }] })
  api.post.mockResolvedValue({ status: 'success', backup_name: 'b1', ...answer })
  wrapper = mount(BackupManager, { global: { plugins: [i18n] } })
  await flushPromises()
}

async function backUp(): Promise<{ text: string; variant: string }> {
  await wrapper.get('.backup-section button').trigger('click')
  await flushPromises()
  const alert = wrapper.getComponent(BaseAlert)
  return { text: alert.props('message'), variant: alert.props('variant') }
}

describe('BackupManager says which embeddings a backup holds (#24132)', () => {
  beforeEach(() => {
    api.get.mockReset()
    api.post.mockReset()
  })

  afterEach(() => {
    wrapper.unmount()
    vi.unstubAllGlobals()
  })

  it('says so when every fact has its embedding', async () => {
    await mountView({ facts_count: 3, embeddings_count: 3 })
    const said = await backUp()
    expect(said.variant).toBe('success')
    expect(said.text).toContain(COMPLETE)
  })

  it.each([
    [2, MISSING],
    [0, '0 of 3 facts'],
  ])('warns when only %i of 3 facts have theirs', async (count, words) => {
    await mountView({ facts_count: 3, embeddings_count: count })
    const said = await backUp()
    expect(said.variant).toBe('warning')
    expect(said.text).toContain('Backup created: b1')
    expect(said.text).toContain(words)
  })

  it('does not speak of embeddings that were not asked for', async () => {
    await mountView({ facts_count: 3, embeddings_count: 0 })
    await wrapper.get('.option-checkbox input').setValue(false)
    expect(await backUp()).toEqual({ text: 'Backup created: b1', variant: 'success' })
  })

  it('tells the same before a restore', async () => {
    const confirm = vi.fn().mockReturnValueOnce(true).mockReturnValueOnce(false)
    vi.stubGlobal('confirm', confirm)
    await mountView({ total_facts_in_backup: 3, embeddings_count: 2 })
    await wrapper.get('.action-btn.restore').trigger('click')
    await flushPromises()

    expect(api.post).toHaveBeenCalledTimes(1)
    expect(confirm.mock.calls[1][0]).toContain('Facts in backup: 3')
    expect(confirm.mock.calls[1][0]).toContain(MISSING)
  })
})
