// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * #20173: SecretAuditLog reads the row `GET /audit/logs` really sends
 * (AuditEntry.to_response_dict in services/audit_logger.py): `timestamp` is
 * epoch SECONDS, the operation is `secret.<verb>` (api/secrets_audit.py), the
 * secret's name is `details.name`, and there is no `metadata` or username.
 */

import { describe, it, expect, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import SecretAuditLog from '../SecretAuditLog.vue'
import type { components } from '@/types/generated/api'

type AuditRow = components['schemas']['AuditEntryResponse']

const FIVE_MINUTES_AGO = Math.floor(Date.now() / 1000) - (5 * 60 + 30)

// A `secret.create` row typed from the generated schema: a missing required field fails
// vue-tsc here (the generated type has an index signature, so an extra field does not).
const createRow: AuditRow = {
  id: '6f1c2f0e-8f44-4f55-a0a1-2f3a5b7c9d10',
  timestamp: FIVE_MINUTES_AGO + 0.25,
  date: '2026-10-31',
  operation: 'secret.create',
  result: 'success',
  user_id: 'alice',
  ip_address: '10.0.0.5',
  session_id: null,
  user_role: null,
  resource: '3b1e5c9a7d20', // pragma: allowlist secret -- the 12-hex hash secret_log_ref makes
  vm_source: 'main',
  vm_name: 'backend',
  details: { name: 'prod-db-credential' },
  performance_ms: null
}

const get = vi.fn()
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get }) }))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

// Every field of the generated row type. The Object.keys equality below is the guard for
// both directions: vue-tsc does not reject an invented field (index signature).
const ROW_FIELDS = {
  id: 1, timestamp: 1, date: 1, operation: 1, result: 1, user_id: 1, ip_address: 1,
  session_id: 1, user_role: 1, resource: 1, vm_source: 1, vm_name: 1, details: 1,
  performance_ms: 1
}

describe('SecretAuditLog (#20173)', () => {
  it('fixture carries exactly the fields of the generated schema row', () => {
    expect(Object.keys(createRow).sort()).toEqual(Object.keys(ROW_FIELDS).sort())
  })

  it('shows the real date, secret name and user of a backend row', async () => {
    get.mockResolvedValue({
      success: true,
      total_returned: 1,
      has_more: false,
      entries: [createRow],
      query: {}
    })
    const wrapper = mount(SecretAuditLog, { global: { plugins: [i18n] } })
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('prod-db-credential')
    expect(text).toContain('alice')
    // seconds read as milliseconds would land in January 1970 and print a date
    expect(text).toContain('5m ago')
    expect(text).not.toContain('1970')
  })

  // #20176: the action filter offers what the server's `secret` group holds (api/audit.py), no more.
  it('offers exactly the operations the backend writes, each with a label', async () => {
    get.mockResolvedValue({ success: true, total_returned: 0, has_more: false, entries: [], query: {} })
    const wrapper = mount(SecretAuditLog, { global: { plugins: [i18n] } })
    await flushPromises()
    const options = wrapper.find('select').findAll('option')
    expect(options.map((o) => o.attributes('value'))).toEqual([
      'all', 'access', 'list', 'create', 'update', 'delete', 'transfer', 'bulk_delete', 'duplicate_cleanup'
    ])
    expect(options.every((o) => o.text().length > 0 && !o.text().includes('secrets.auditLog'))).toBe(true)
  })

  it('sends the filtered operation as secret.<verb>', async () => {
    get.mockClear()
    get.mockResolvedValue({ success: true, total_returned: 0, has_more: false, entries: [], query: {} })
    const wrapper = mount(SecretAuditLog, { global: { plugins: [i18n] } })
    await flushPromises()
    await wrapper.find('select').setValue('bulk_delete')
    await flushPromises()
    expect(String(get.mock.calls.at(-1)?.[0])).toContain('operation=secret.bulk_delete')
  })
})

// The server does the filtering and paging, and sends the actor's name when it has one.
describe('SecretAuditLog server-side filters (#20173)', () => {
  const named = { ...createRow, user_id: '0b1c9a52-user', user_name: 'Alice Admin' }
  const page = (entries: AuditRow[], hasMore = false) => ({
    success: true,
    total_returned: entries.length,
    has_more: hasMore,
    entries,
    query: {}
  })
  const asked = () => new URLSearchParams(String(get.mock.calls.at(-1)?.[0]).split('?')[1])

  async function opened(reply = page([named], true)) {
    get.mockReset()
    get.mockResolvedValue(reply)
    const wrapper = mount(SecretAuditLog, { global: { plugins: [i18n] } })
    await flushPromises()
    return wrapper
  }
  const userSelect = (w: Awaited<ReturnType<typeof opened>>) => w.findAll('select')[1]
  const nextButton = (w: Awaited<ReturnType<typeof opened>>) =>
    w.findAll('button').find((b) => b.text() === en.common.next)!

  it('shows the user name, in the row and in the user filter, and the id only without one', async () => {
    const wrapper = await opened(page([named, { ...createRow, id: 'b', user_id: 'service:worker' }]))

    expect(wrapper.text()).toContain('Alice Admin')
    expect(wrapper.text()).not.toContain('0b1c9a52-user')
    const options = userSelect(wrapper).findAll('option')
    expect(options.map((o) => o.text()).slice(1)).toEqual(['Alice Admin', 'service:worker'])
    expect(options[1].attributes('value')).toBe('0b1c9a52-user')
  })

  it('asks the server for secret operations only, from thirty days back by default', async () => {
    await opened()

    expect(asked().get('operation_group')).toBe('secret')
    const days = (Date.now() - Date.parse(asked().get('start_time')!)) / 86_400_000
    expect(Math.round(days)).toBe(30)
  })

  it('asks from the chosen start, and from the first entry when a custom period has none', async () => {
    const wrapper = await opened()
    await wrapper.find('[data-testid="period"]').setValue('custom')
    await flushPromises()
    expect(asked().get('start_time')).toBe(new Date(0).toISOString())
    expect(wrapper.text()).toContain(en.secrets.auditLog.customStartHint)

    await wrapper.find('[data-testid="start-date"]').setValue('2026-10-01T00:00')
    await flushPromises()
    expect(asked().get('start_time')).toBe(new Date('2026-10-01T00:00').toISOString())
  })

  it('filters by user on the server, from the first page, keeping the other users selectable', async () => {
    const wrapper = await opened(page([named, { ...createRow, id: 'b' }], true))
    await nextButton(wrapper).trigger('click')
    await flushPromises()
    expect(asked().get('offset')).toBe('50')

    get.mockResolvedValue(page([named]))
    await userSelect(wrapper).setValue('0b1c9a52-user')
    await flushPromises()

    expect(asked().get('user_id')).toBe('0b1c9a52-user')
    expect(asked().get('offset')).toBe('0')
    expect(userSelect(wrapper).findAll('option')).toHaveLength(3)
  })

  it('keeps a way back from an empty later page', async () => {
    const wrapper = await opened(page([named], true))
    get.mockResolvedValue(page([]))
    await nextButton(wrapper).trigger('click')
    await flushPromises()

    const previous = wrapper.findAll('button').find((b) => b.text() === en.common.previous)
    expect(previous?.attributes('disabled')).toBeUndefined()
  })

  it('says the log could not be read instead of showing it empty', async () => {
    get.mockReset()
    get.mockRejectedValue(new Error('500'))
    const wrapper = mount(SecretAuditLog, { global: { plugins: [i18n] } })
    await flushPromises()

    expect(wrapper.find('[role="alert"]').text()).toBe(en.secrets.auditLog.loadFailed)
    expect(wrapper.text()).not.toContain(en.secrets.auditLog.noEntries)
  })
})

describe('SecretAuditLog action labels (#20173)', () => {
  async function rowOf(operation: string) {
    get.mockReset()
    get.mockResolvedValue({
      success: true,
      total_returned: 1,
      has_more: false,
      entries: [{ ...createRow, operation }],
      query: {}
    })
    const wrapper = mount(SecretAuditLog, { global: { plugins: [i18n] } })
    await flushPromises()
    // the row only: the action select holds every label
    return wrapper.find('.custom-scrollbar').text()
  }

  it('labels the removal of duplicate secrets', async () => {
    expect(await rowOf('secret.duplicate_cleanup')).toContain(en.secrets.auditLog.duplicateCleanup)
  })

  it.each(['secret.rewrap', 'secret.constructor'])('shows %s, which it does not know, by its raw name', async (name) => {
    expect(await rowOf(name)).toContain(name)
  })
})
