// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** The daily knowledge backup had no screen: when it stopped or failed, nobody was told (#22665). */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import KnowledgeBackupCard from './KnowledgeBackupCard.vue'

const L = en.backupsView.knowledge
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const RUNNING = {
  status: 'running', schedule_hour_utc: 2, timestamp: '2026-12-28T10:00:00+00:00', next_run_at: '2026-12-29T02:00:00+00:00',
  last_backup_at: '2026-12-28T02:00:09+00:00', last_backup_result: { status: 'success', facts_count: 12 },
}
let wrapper: VueWrapper

async function open(respond: () => Response | Promise<Response>) {
  const fetchMock = vi.fn(async (_url: unknown) => respond())
  vi.stubGlobal('fetch', fetchMock)
  wrapper = mount(KnowledgeBackupCard, { global: { plugins: [i18n] } })
  await flushPromises()
  return fetchMock
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
const has = (id: string) => wrapper.find(`[data-testid="${id}"]`).exists()

afterEach(() => {
  wrapper.unmount()
  vi.unstubAllGlobals()
})

describe('KnowledgeBackupCard (#22665)', () => {
  it('reads the state from the main backend and shows the last and the next run', async () => {
    const fetchMock = await open(() => json(RUNNING))
    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/system\/backup\/status$/)
    for (const text of [L.running, L.succeeded, L.nextRun]) expect(wrapper.text()).toContain(text)
    expect(has('knowledge-backup-problem')).toBe(false)
  })

  it('says that it is loading until the answer is there', async () => {
    await open(() => new Promise<Response>(() => {}))
    expect(wrapper.get('[role="status"]').text()).toContain(L.loading)
  })

  it('says so when no backup ran since the backend started, which is no failure', async () => {
    await open(() => json({ ...RUNNING, last_backup_at: null, last_backup_result: null }))
    expect(wrapper.text()).toContain(L.noRunYet)
    expect(wrapper.text()).not.toContain(L.succeeded)
    expect(has('knowledge-backup-problem')).toBe(false)
  })

  it.each([
    ['the last run failed', { ...RUNNING, last_backup_result: { status: 'error', message: 'disk' } }, L.failedHint],
    ['the last run ended in a way nobody knows', { ...RUNNING, last_backup_result: { status: 'partial' } }, L.failedHint],
    ['a run failed that has no time', { ...RUNNING, last_backup_at: null, last_backup_result: { status: 'error' } }, L.failedHint],
    ['it is stopped', { ...RUNNING, status: 'stopped' }, L.stoppedHint],
  ])('tells the administrator when %s', async (_case, body, hint) => {
    await open(() => json(body))
    expect(wrapper.get('[data-testid="knowledge-backup-problem"]').text()).toContain(hint)
  })

  it('tells a backup that is not started from one that stopped', async () => {
    await open(() => json({ status: 'unavailable', message: 'x', timestamp: RUNNING.timestamp }))
    expect(wrapper.get('[data-testid="knowledge-backup-problem"]').text()).toContain(L.notStartedHint)
    expect(wrapper.text()).toContain(L.notStarted)
    expect(wrapper.text()).not.toContain(L.stopped)
  })

  it('asks again on Retry while the backup is not started (#24267)', async () => {
    let up = false
    const fetchMock = await open(() => json(up ? RUNNING : { status: 'unavailable', timestamp: RUNNING.timestamp }))
    up = true
    await wrapper.get('[data-testid="knowledge-backup-problem"] button').trigger('click')
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain(L.running)
    expect(has('knowledge-backup-problem')).toBe(false)
  })

  it('offers no Retry for a backup that stopped', async () => {
    await open(() => json({ ...RUNNING, status: 'stopped' }))
    expect(wrapper.find('[data-testid="knowledge-backup-problem"] button').exists()).toBe(false)
  })

  it('a state that cannot be read is an error with a retry, not a stopped backup', async () => {
    let up = false
    await open(() => (up ? json(RUNNING) : json({ detail: 'no' }, 403)))
    expect(has('knowledge-backup-error')).toBe(true)
    expect(wrapper.text()).not.toContain(L.stopped)
    up = true
    await wrapper.get('[data-testid="knowledge-backup-error"] button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(L.running)
  })
})
