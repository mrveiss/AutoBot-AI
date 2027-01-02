// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * BackupsView — destination, status and deletion (#13307).
 *
 * The reported symptom was "no idea where they are created". `backup_path` was
 * already in `BackupResponse` and the page had **zero** references to it.
 *
 * Auditing the view turned up something worse, and silent. The API field is
 * `status` (`models/schemas.py` `BackupResponse`); the TypeScript type declared
 * `state`, and the template read `backup.state` throughout. Every read was
 * `undefined`, so:
 *
 *   * the Status column rendered blank, and
 *   * `v-if="backup.state === 'completed'"` was never true, so the **Restore
 *     button never appeared for any backup** — a feature that shipped, was
 *     typed, and could not be reached.
 *
 * Nothing raises for either: TypeScript was satisfied because the interface
 * agreed with the template, and both were wrong about the wire format. Only a
 * test that renders a real API payload catches it, which is what this is.
 */

import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { enableAutoUnmount, mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import BackupsView from './BackupsView.vue'
import { BACKUP_POLL_MS } from '@/constants/api-timeouts'
import { useAuthStore } from '@/stores/auth'
import en from '@/locales/en.json'

const showToast = vi.hoisted(() => vi.fn())
vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  useToast: () => ({ showToast }),
}))

enableAutoUnmount(afterEach)

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

/** Exactly the shape `BackupResponse` serialises — `status`, not `state`. */
const COMPLETED_BACKUP = {
  id: 1,
  backup_id: 'abc123def456',
  node_id: 'node-a',
  service_type: 'redis',
  backup_path: '/var/lib/slm/backups/abc123def456_20260804_101500.rdb',
  status: 'completed',
  size_bytes: 2048,
  checksum: 'deadbeef',
  error: null,
  started_at: '2026-08-04T10:15:00Z',
  completed_at: '2026-08-04T10:15:30Z',
  created_at: '2026-08-04T10:15:00Z',
  restorable: true,
}

const IN_PROGRESS_BACKUP = {
  ...COMPLETED_BACKUP,
  id: 2,
  backup_id: 'running00000',
  backup_path: null,
  status: 'in_progress',
  completed_at: null,
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

const RULES = { node_roles: ['backend', 'main'], clock_skew_tolerance_s: 120, server_time: '2026-08-04T12:00:00Z' }

function routeBody(url: string) {
  if (url.includes('/stateful/secrets-backup-rules')) return RULES
  if (url.includes('/stateful/restores')) return { restores: [] }
  if (url.includes('/stateful/backups')) return { backups: [COMPLETED_BACKUP, IN_PROGRESS_BACKUP], total: 2 }
  return { nodes: [], total: 0 }
}

async function mountBackups() {
  const wrapper = mount(BackupsView, { global: { plugins: [i18n] } })
  await flushPromises()
  await flushPromises()
  return wrapper
}

describe('BackupsView (#13307)', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    setActivePinia(createPinia())
    fetchMock = vi.fn(async (url: string) => jsonResponse(routeBody(String(url))))
    vi.stubGlobal('fetch', fetchMock)
    vi.spyOn(window, 'confirm').mockReturnValue(true)
  })

  // #15225: replication management moved to the Orchestration "replication"
  // tab (which mounts ReplicationView.vue) — BackupsView.vue no longer owns
  // a tab bar or a replications surface at all.
  it('has no Replications tab or replication API calls (#15225)', async () => {
    const wrapper = await mountBackups()

    expect(wrapper.text()).not.toContain('Replications')
    expect(
      fetchMock.mock.calls.some((c) => String(c[0]).includes('/stateful/replications'))
    ).toBe(false)
  })

  it('shows where each backup was written', async () => {
    const wrapper = await mountBackups()

    expect(wrapper.text()).toContain(COMPLETED_BACKUP.backup_path)
  })

  it('says so plainly when a backup has no stored file yet', async () => {
    const wrapper = await mountBackups()

    // `backup_path` is null until the copy to SLM storage succeeds. Rendering
    // an empty cell there would read as "somewhere unknown", which is the
    // confusion this issue is about.
    expect(wrapper.text()).toContain(en.backupsView.locationPending)
  })

  it('renders the status the API actually sends', async () => {
    const wrapper = await mountBackups()

    // Blank before the fix: the template read `backup.state`, which does not
    // exist on the wire.
    expect(wrapper.text()).toContain('completed')
    expect(wrapper.text()).toContain('in_progress')
  })

  it('offers Restore for a completed backup', async () => {
    const wrapper = await mountBackups()

    const restore = wrapper.findAll('button').filter((b) => b.text() === en.backupsView.restore)
    expect(restore.length, 'the Restore button never rendered — it was gated on a field that is always undefined').toBe(
      1,
    )
  })

  it('does not offer Restore for a backup the API cannot restore (#19455)', async () => {
    // Restoring a PostgreSQL dump through the Redis path replaced dump.rdb and destroyed the Redis data.
    const postgres = { ...COMPLETED_BACKUP, id: 3, backup_id: 'pg0000000000', service_type: 'postgres', restorable: false }
    fetchMock.mockImplementation(async (url: string) =>
      jsonResponse(String(url).includes('/stateful/backups') ? { backups: [postgres], total: 1 } : routeBody(String(url))),
    )
    const wrapper = await mountBackups()

    expect(wrapper.findAll('button').filter((b) => b.text() === en.backupsView.restore)).toHaveLength(0)
    expect(wrapper.findAll('button').filter((b) => b.text() === en.backupsView.delete)).toHaveLength(1)
  })

  it('does not offer Restore or Delete while a backup is still running', async () => {
    const wrapper = await mountBackups()

    const deletes = wrapper.findAll('button').filter((b) => b.text() === en.backupsView.delete)
    // Only the completed row: deleting a running backup would race its own
    // writer, and the API rejects it with 409 anyway.
    expect(deletes.length).toBe(1)
  })

  it('deletes through the API and refreshes the list', async () => {
    const wrapper = await mountBackups()
    fetchMock.mockClear()

    const del = wrapper.findAll('button').find((b) => b.text() === en.backupsView.delete)
    await del!.trigger('click')
    await flushPromises()

    const call = fetchMock.mock.calls.find(
      (c) => String(c[0]).includes(`/stateful/backups/${COMPLETED_BACKUP.backup_id}`) &&
        (c[1] as RequestInit)?.method === 'DELETE',
    )
    expect(call, 'no DELETE request was issued for the backup').toBeDefined()

    // The list must be re-read, or the deleted row lingers until a manual reload.
    const refetched = fetchMock.mock.calls.filter(
      (c) => String(c[0]).includes('/stateful/backups') && !(c[1] as RequestInit)?.method?.includes('DELETE'),
    )
    expect(refetched.length).toBeGreaterThan(0)
  })

  it('confirms before deleting, because the stored file goes with it', async () => {
    const wrapper = await mountBackups()
    vi.mocked(window.confirm).mockReturnValue(false)
    fetchMock.mockClear()

    const del = wrapper.findAll('button').find((b) => b.text() === en.backupsView.delete)
    await del!.trigger('click')
    await flushPromises()

    const deleteCalls = fetchMock.mock.calls.filter((c) => (c[1] as RequestInit)?.method === 'DELETE')
    expect(deleteCalls.length, 'a declined confirm still issued the DELETE').toBe(0)
  })

  it('says why a backup failed (#24102)', async () => {
    const failed = { ...COMPLETED_BACKUP, status: 'failed', service_type: 'secrets', error: 'no registered backend node' }
    fetchMock.mockImplementation(async (url: string) =>
      jsonResponse(String(url).includes('/stateful/backups') ? { backups: [failed], total: 1 } : routeBody(String(url))),
    )
    expect((await mountBackups()).get('tbody').text()).toContain('no registered backend node')
  })

  it('shows the whole ID of a backup and starts one of the secrets store (#24102)', async () => {
    const node = { node_id: 'node-a', hostname: 'backend', ip_address: '192.0.2.1', status: 'online', roles: ['backend'] }
    fetchMock.mockImplementation(async (url: string) =>
      jsonResponse(String(url).includes('/nodes') ? { nodes: [node], total: 1, page: 1, per_page: 100 } : routeBody(String(url))),
    )
    const wrapper = await mountBackups()
    expect(wrapper.find('tbody td').text()).toBe(COMPLETED_BACKUP.backup_id)

    await wrapper.findAll('button').find((b) => b.text() === en.backupsView.createBackup)!.trigger('click')
    await flushPromises()
    const [nodes, types] = [...document.body.querySelectorAll('select')]
    for (const [select, value] of [[nodes, 'node-a'], [types, 'secrets']] as const) {
      select!.value = value
      select!.dispatchEvent(new Event('change'))
    }
    await flushPromises()
    const create = [...document.body.querySelectorAll('button')].filter((b) => b.textContent?.trim() === en.backupsView.createBackup)
    create.pop()!.click()
    await flushPromises()

    const posted = fetchMock.mock.calls.find((c) => (c[1] as RequestInit)?.method === 'POST')
    expect(String(posted?.[0])).toContain('/stateful/backups')
    expect(JSON.parse(String((posted?.[1] as RequestInit).body))).toEqual({ node_id: 'node-a', service_type: 'secrets' })
  })

  it('shows the knowledge backup to administrators only, whom alone its route answers (#22665)', async () => {
    const asked = () => fetchMock.mock.calls.some((c) => String(c[0]).includes('/system/backup/status'))
    expect((await mountBackups()).find('[data-testid="knowledge-backup"]').exists()).toBe(false)
    expect(asked()).toBe(false)

    useAuthStore().user = { username: 'admin', isAdmin: true }
    expect((await mountBackups()).find('[data-testid="knowledge-backup"]').exists()).toBe(true)
    expect(asked()).toBe(true)
  })
})

const NODES = [
  { node_id: 'node-a', hostname: 'app-host', ip_address: '192.0.2.1', status: 'online', roles: ['backend'] },
  { node_id: 'node-b', hostname: 'cache-host', ip_address: '192.0.2.2', status: 'online', roles: ['redis'] },
]

const restoreRecord = (state: string, message: string) => ({
  job_id: 'job-1',
  backup_id: COMPLETED_BACKUP.backup_id,
  node_id: 'node-b',
  state,
  message,
  started_at: '2026-08-04T11:00:00Z',
  ended_at: state === 'running' ? null : '2026-08-04T11:01:00Z',
})

/** A server whose answers a test changes as it goes. */
function server(given: { backups?: unknown[]; restores?: unknown[]; nodes?: unknown[] } = {}) {
  const state = {
    backups: given.backups ?? [COMPLETED_BACKUP],
    restores: given.restores ?? [],
    nodes: given.nodes ?? NODES,
    listFails: false,
    refuse: '',
  }
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const path = String(url)
    if (init?.method && init.method !== 'GET') {
      if (state.refuse) return jsonResponse({ detail: state.refuse }, 409)
      return init.method === 'DELETE' ? new Response(null, { status: 204 }) : jsonResponse({ success: true })
    }
    if (path.includes('/stateful/secrets-backup-rules')) return jsonResponse(RULES)
    if (path.includes('/stateful/restores')) {
      return state.listFails ? jsonResponse({ detail: 'db away' }, 500) : jsonResponse({ restores: state.restores })
    }
    if (path.includes('/stateful/backups')) {
      return state.listFails ? jsonResponse({ detail: 'db away' }, 500) : jsonResponse({ backups: state.backups })
    }
    return jsonResponse({ nodes: state.nodes, total: state.nodes.length, page: 1, per_page: 100 })
  })
  vi.stubGlobal('fetch', fetchMock)
  const reads = (part: string) =>
    fetchMock.mock.calls.filter((c) => String(c[0]).includes(part) && (c[1]?.method ?? 'GET') === 'GET').length
  return { state, reads }
}

async function settle(ms = 0) {
  await vi.advanceTimersByTimeAsync(ms)
  await flushPromises()
  await flushPromises()
}

async function openPage() {
  const wrapper = mount(BackupsView, { global: { plugins: [i18n] } })
  await settle()
  return wrapper
}

type Page = Awaited<ReturnType<typeof openPage>>
const button = (wrapper: Page, text: string) => wrapper.findAll('button').find((b) => b.text() === text)!
const inBody = <T extends Element>(selector: string) => [...document.body.querySelectorAll<T>(selector)]

async function choose(select: HTMLSelectElement, value: string) {
  select.value = value
  select.dispatchEvent(new Event('change'))
  await settle()
}

async function openDialog(wrapper: Page, service: string) {
  await button(wrapper, en.backupsView.createBackup).trigger('click')
  await settle()
  const [nodes, types] = inBody<HTMLSelectElement>('select')
  await choose(types!, service)
  return nodes!
}

const ACTIONS = {
  start: {
    unlisted: en.backupsView.createdButNotListed,
    failed: en.backupsView.createFailed,
    run: async (wrapper: Page) => {
      await choose(await openDialog(wrapper, 'redis'), 'node-b')
      inBody<HTMLButtonElement>('[data-testid="create-backup-submit"]')[0]!.click()
    },
  },
  restore: {
    unlisted: en.backupsView.restoreStartedButNotListed,
    failed: en.backupsView.restoreFailed,
    run: async (wrapper: Page) => button(wrapper, en.backupsView.restore).trigger('click'),
  },
  delete: {
    unlisted: en.backupsView.deletedButNotListed,
    failed: en.backupsView.deleteFailed,
    run: async (wrapper: Page) => button(wrapper, en.backupsView.delete).trigger('click'),
  },
}

describe('BackupsView: actions, and work that ends later (#24267, #24387)', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] })
    setActivePinia(createPinia())
    showToast.mockClear()
    vi.spyOn(window, 'confirm').mockReturnValue(true)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it.each(Object.entries(ACTIONS))('after a %s that worked, says that only the list could not be read', async (_n, action) => {
    const { state } = server()
    const wrapper = await openPage()
    state.listFails = true
    await action.run(wrapper)
    await settle()

    expect(showToast.mock.calls).toEqual([[action.unlisted, 'warning']])
    expect(wrapper.get('[data-testid="backups-error"]').text()).toContain('db away')
  })

  it.each(Object.entries(ACTIONS))("a refused %s says the server's reason and reads the list again", async (_n, action) => {
    const { state, reads } = server()
    const wrapper = await openPage()
    state.refuse = 'Backup is being restored'
    const before = reads('/stateful/backups')
    await action.run(wrapper)
    await settle()

    expect(showToast.mock.calls).toEqual([[`${action.failed}: Backup is being restored`, 'error']])
    expect(reads('/stateful/backups')).toBe(before + 1)
  })

  it('offers a secrets backup only for nodes with the backend role', async () => {
    server()
    const nodes = await openDialog(await openPage(), 'secrets')

    expect([...nodes.options].map((option) => option.value)).toEqual(['', 'node-a'])
    expect(document.body.textContent).not.toContain(en.backupsView.noBackendNode)
  })

  it('says so when no node has the backend role', async () => {
    server({ nodes: [NODES[1]] })
    const nodes = await openDialog(await openPage(), 'secrets')

    expect([...nodes.options].map((option) => option.value)).toEqual([''])
    expect(document.body.textContent).toContain(en.backupsView.noBackendNode)
  })

  it.each(['pending', 'in_progress'])('follows a %s backup until it has ended, and no longer', async (status) => {
    const { state, reads } = server({ backups: [{ ...COMPLETED_BACKUP, status }] })
    const wrapper = await openPage()
    state.backups = [COMPLETED_BACKUP]
    await settle(BACKUP_POLL_MS)
    expect(wrapper.get('tbody').text()).toContain('completed')

    const ended = reads('/stateful/backups')
    await settle(BACKUP_POLL_MS * 3)
    expect(reads('/stateful/backups')).toBe(ended)
  })

  it('stops following once the page is left', async () => {
    const { reads } = server({ backups: [IN_PROGRESS_BACKUP] })
    const wrapper = await openPage()
    const followed = reads('/stateful/backups')
    await settle(BACKUP_POLL_MS)
    expect(reads('/stateful/backups')).toBeGreaterThan(followed)

    wrapper.unmount()
    const left = reads('/stateful/backups')
    await settle(BACKUP_POLL_MS * 3)
    expect(reads('/stateful/backups')).toBe(left)
  })

  it('shows a running restore with its backup and node, then how it ended', async () => {
    const { state, reads } = server({ restores: [restoreRecord('running', 'Restore is running')] })
    const wrapper = await openPage()
    const shown = () => wrapper.get('[data-testid="restore"]').text()
    expect(shown()).toContain(en.backupsView.restores.state.running)
    expect(shown()).toContain(`Backup ${COMPLETED_BACKUP.backup_id} to cache-host`)

    state.restores = [restoreRecord('succeeded', 'Restore completed. Redis status: PONG')]
    await settle(BACKUP_POLL_MS)
    expect(shown()).toContain(en.backupsView.restores.state.succeeded)
    expect(shown()).toContain('Redis status: PONG')

    const ended = reads('/stateful/restores')
    await settle(BACKUP_POLL_MS * 3)
    expect(reads('/stateful/restores')).toBe(ended)
  })

  it.each([
    ['failed', 'Redis was not stopped and its data is unchanged'],
    ['failed', 'Redis runs on the data it had before'],
    ['interrupted', 'The server was restarted while this restore was running'],
  ] as const)('shows a %s restore with its message when the page is opened', async (state, message) => {
    server({ restores: [restoreRecord(state, message)] })
    const wrapper = await openPage()

    const shown = wrapper.get('[data-testid="restore"]').text()
    expect(shown).toContain(en.backupsView.restores.state[state])
    expect(shown).toContain(message)
    expect(shown).not.toContain(en.backupsView.restores.state.running)
  })

  it.each([
    ['restarted', en.backupsView.restores.code.restarted],
    ['a-code-this-page-does-not-know', 'stored message'],
    [null, 'stored message'],
  ])('words a restore with the code %s, and shows the stored message without a known one', async (code, text) => {
    server({ restores: [{ ...restoreRecord('interrupted', 'stored message'), code }] })
    const shown = (await openPage()).get('[data-testid="restore"]').text()

    expect(shown).toContain(text)
    expect(shown.includes('stored message')).toBe(text === 'stored message')
  })

  it('tells restores that could not be read from none', async () => {
    const { state } = server()
    state.listFails = true
    const wrapper = await openPage()
    expect(wrapper.get('[data-testid="restores-error"]').text()).toContain('db away')
    expect(wrapper.text()).not.toContain(en.backupsView.restores.empty)

    state.listFails = false
    await wrapper.get('[data-testid="restores-error"] button').trigger('click')
    await settle()
    expect(wrapper.text()).toContain(en.backupsView.restores.empty)
  })

  const announced = (wrapper: Page) => wrapper.get('[data-testid="restores-announcement"]').text()

  it('announces a restore when it ends, and nothing at the first read', async () => {
    const { state } = server({ restores: [restoreRecord('running', 'Restore is running')] })
    const wrapper = await openPage()
    expect(announced(wrapper)).toBe('')

    state.restores = [restoreRecord('failed', 'Redis was not stopped')]
    await settle(BACKUP_POLL_MS)
    expect(announced(wrapper)).toBe(
      `Restore of backup ${COMPLETED_BACKUP.backup_id} to cache-host has ended: ${en.backupsView.restores.state.failed}.`,
    )
  })

  it('announces nothing for restores that had ended before the page was opened', async () => {
    server({ restores: [restoreRecord('succeeded', 'Restore completed')] })
    expect(announced(await openPage())).toBe('')
  })

  it('keeps the alert in place while it reads again', async () => {
    const { state } = server({ backups: [IN_PROGRESS_BACKUP] })
    const wrapper = await openPage()
    state.listFails = true
    await settle(BACKUP_POLL_MS)
    const alert = wrapper.get('[data-testid="backups-error"]').element

    await settle(BACKUP_POLL_MS)
    expect(wrapper.get('[data-testid="backups-error"]').element).toBe(alert)

    state.listFails = false
    await settle(BACKUP_POLL_MS)
    expect(wrapper.find('[data-testid="backups-error"]').exists()).toBe(false)
  })

  it('adds no read while one is under way, and shows the slow answer', async () => {
    const { reads } = server({ backups: [IN_PROGRESS_BACKUP] })
    const answer = vi.mocked(fetch).getMockImplementation()!
    let release = (): void => {}
    let slow = false
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (slow && String(url).includes('/stateful/backups')) {
        await new Promise<void>((resolve) => (release = resolve))
        return jsonResponse({ backups: [COMPLETED_BACKUP] })
      }
      return answer(url, init)
    })
    const wrapper = await openPage()
    slow = true
    await settle(BACKUP_POLL_MS)
    const asked = reads('/stateful/backups')

    await settle(BACKUP_POLL_MS * 2)
    expect(reads('/stateful/backups')).toBe(asked)

    release()
    await settle()
    expect(wrapper.get('tbody').text()).toContain('completed')
  })

  it('says why the nodes are missing, not that no node has the backend role', async () => {
    server()
    const answer = vi.mocked(fetch).getMockImplementation()!
    vi.mocked(fetch).mockImplementation(async (url, init) =>
      String(url).includes('/nodes') ? jsonResponse({ detail: 'fleet away' }, 500) : answer(url, init),
    )
    await openDialog(await openPage(), 'secrets')

    expect(document.body.textContent).toContain(en.backupsView.nodesUnreadable)
    expect(document.body.textContent).not.toContain(en.backupsView.noBackendNode)
    expect(inBody('label[for="create-backup-node"]')).toHaveLength(1)
    expect(inBody('select#create-backup-node')).toHaveLength(1)
  })

  it('says that the roles are being read, not that there is no node', async () => {
    server()
    const answer = vi.mocked(fetch).getMockImplementation()!
    vi.mocked(fetch).mockImplementation(async (url, init) =>
      String(url).includes('secrets-backup-rules') ? new Promise<Response>(() => {}) : answer(url, init),
    )
    await openDialog(await openPage(), 'secrets')

    expect(document.body.textContent).toContain(en.backupsView.nodesLoading)
    expect(document.body.textContent).not.toContain(en.backupsView.noBackendNode)
  })
})
