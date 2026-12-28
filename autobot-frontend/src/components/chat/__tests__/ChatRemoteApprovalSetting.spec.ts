// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Component tests for the Slack remote approval setting (#23307): reading the target, choosing an own secret,
 * saving, removing, and the 409 / 503 messages.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'

const call = vi.fn()
vi.mock('@/utils/ApiClient', () => ({ default: { call: (...a: unknown[]) => call(...a) } }))

import ChatRemoteApprovalSetting from '../ChatRemoteApprovalSetting.vue'

const SID = 'sess-1'
const ROUTE = '/api/chat/sessions/{session_id}/remote-approval'
const i18n = createI18n({
  legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en: {} }, missingWarn: false, fallbackWarn: false,
})

function data(extra: Record<string, unknown> = {}) {
  return { data: { session_id: SID, registered: false, unverified: false, revoked: false, ...extra } }
}

function answer(state: Record<string, unknown>) {
  call.mockImplementation(async (method: string, path: string) => {
    if (path === '/api/chat/remote-approval/accounts') return { data: { accounts: [{ id: 'sec-1', name: 'My Slack' }] } }
    if (method === 'get') return data(state)
    return data({ registered: method === 'put' })
  })
}

async function mountSetting() {
  const wrapper = mount(ChatRemoteApprovalSetting, { props: { sessionId: SID }, global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  call.mockReset()
})

describe('ChatRemoteApprovalSetting', () => {
  it('reads the current target for the session and lists the caller-owned accounts from the owner-scoped route', async () => {
    answer({ registered: true })
    const wrapper = await mountSetting()
    expect(call).toHaveBeenCalledWith('get', ROUTE, { path: { session_id: SID } })
    expect(call).toHaveBeenCalledWith('get', '/api/chat/remote-approval/accounts')
    expect(call).not.toHaveBeenCalledWith('get', '/api/secrets/')
    expect(wrapper.find('[data-testid="remote-approval-secret"] option[value="sec-1"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="remote-approval-clear"]').exists()).toBe(true)
  })

  it('shows revoked and unverified states', async () => {
    answer({ revoked: true })
    expect((await mountSetting()).find('[data-testid="remote-approval-revoked"]').exists()).toBe(true)
    answer({ unverified: true })
    expect((await mountSetting()).find('[data-testid="remote-approval-unverified"]').exists()).toBe(true)
  })

  it('saves the chosen secret alone with PUT (no channel)', async () => {
    answer({})
    const wrapper = await mountSetting()
    await wrapper.find('[data-testid="remote-approval-secret"]').setValue('sec-1')
    await wrapper.find('[data-testid="remote-approval-save"]').trigger('click')
    await flushPromises()
    expect(call).toHaveBeenCalledWith('put', ROUTE, {
      path: { session_id: SID }, body: { secret_id: 'sec-1' },
    })
  })

  it('removes the target with DELETE', async () => {
    answer({ registered: true })
    const wrapper = await mountSetting()
    await wrapper.find('[data-testid="remote-approval-clear"]').trigger('click')
    await flushPromises()
    expect(call).toHaveBeenCalledWith('delete', ROUTE, { path: { session_id: SID } })
  })

  it.each([
    [409, 'chat.settings.remoteApproval.errorUnusable'],
    [503, 'chat.settings.remoteApproval.errorUnavailable'],
  ])('maps HTTP %i to its message', async (status, key) => {
    answer({})
    const wrapper = await mountSetting()
    call.mockRejectedValueOnce(new HttpError(status))
    await wrapper.find('[data-testid="remote-approval-secret"]').setValue('sec-1')
    await wrapper.find('[data-testid="remote-approval-save"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="remote-approval-error"]').text()).toBe(key)
  })

  it("keeps the current session's target when the previous session's read finishes afterwards", async () => {
    let releaseOldRead: (v: unknown) => void = () => {}
    call.mockImplementation((method: string, path: string, opts?: { path?: { session_id?: string } }) => {
      if (path === '/api/chat/remote-approval/accounts') return Promise.resolve({ data: { accounts: [{ id: 'sec-1', name: 'S' }] } })
      if (method === 'get' && opts?.path?.session_id === SID) return new Promise((resolve) => { releaseOldRead = resolve })
      return Promise.resolve(data({ session_id: 'sess-2', registered: true }))
    })
    const wrapper = mount(ChatRemoteApprovalSetting, { props: { sessionId: SID }, global: { plugins: [i18n] } })
    await flushPromises()
    await wrapper.setProps({ sessionId: 'sess-2' })
    await flushPromises()
    expect(wrapper.find('[data-testid="remote-approval-clear"]').exists()).toBe(true)
    releaseOldRead(data({ registered: false }))
    await flushPromises()
    expect(wrapper.find('[data-testid="remote-approval-clear"]').exists()).toBe(true)
  })

  it('drops a save completion that arrives after the session changed', async () => {
    let releasePut: (v: unknown) => void = () => {}
    call.mockImplementation((method: string, path: string) => {
      if (path === '/api/chat/remote-approval/accounts') return Promise.resolve({ data: { accounts: [{ id: 'sec-1', name: 'S' }] } })
      if (method === 'put') return new Promise((resolve) => { releasePut = resolve })
      return Promise.resolve(data({}))
    })
    const wrapper = mount(ChatRemoteApprovalSetting, { props: { sessionId: SID }, global: { plugins: [i18n] } })
    await flushPromises()
    await wrapper.find('[data-testid="remote-approval-secret"]').setValue('sec-1')
    await wrapper.find('[data-testid="remote-approval-save"]').trigger('click')
    await wrapper.setProps({ sessionId: 'sess-2' })
    await flushPromises()
    releasePut(data({ registered: true }))
    await flushPromises()
    expect(wrapper.find('[data-testid="remote-approval-clear"]').exists()).toBe(false)
  })

  it('shows an accounts load failure that a later state load does not clear, and retries it', async () => {
    let failAccounts = true
    call.mockImplementation(async (method: string, path: string) => {
      if (path === '/api/chat/remote-approval/accounts') {
        if (failAccounts) throw new HttpError(500)
        return { data: { accounts: [{ id: 'sec-1', name: 'My Slack' }] } }
      }
      return data({})
    })
    const wrapper = await mountSetting()
    expect(wrapper.find('[data-testid="remote-approval-accounts-error"]').exists()).toBe(true)
    await wrapper.setProps({ sessionId: 'sess-2' })
    await flushPromises()
    expect(wrapper.find('[data-testid="remote-approval-accounts-error"]').exists()).toBe(true)
    failAccounts = false
    await wrapper.find('[data-testid="remote-approval-accounts-retry"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="remote-approval-accounts-error"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="remote-approval-secret"] option[value="sec-1"]').exists()).toBe(true)
  })

  it('labels a stored Slack token by its date, since every one has the same stored name', async () => {
    call.mockImplementation(async (_m: string, path: string) => {
      if (path === '/api/chat/remote-approval/accounts') {
        return {
          data: {
            accounts: [
              { id: 'a1aaaaaa-1', name: 'connector:slack:u1:auth', created_at: '2026-12-19T10:00:00' },
              { id: 'b2bbbbbb-2', name: 'connector:slack:u2:auth', created_at: '2026-12-19T15:00:00' },
            ],
          },
        }
      }
      return data({})
    })
    const labelled = createI18n({
      legacy: false, locale: 'en', messages: { en: { chat: { settings: { remoteApproval: { slackAccountOption: 'Slack account added {date} ({id})' } } } } },
    })
    const wrapper = mount(ChatRemoteApprovalSetting, { props: { sessionId: SID }, global: { plugins: [labelled] } })
    await flushPromises()
    const option = wrapper.find('[data-testid="remote-approval-secret"] option[value="a1aaaaaa-1"]')
    const sameDay = wrapper.find('[data-testid="remote-approval-secret"] option[value="b2bbbbbb-2"]')
    expect(option.text()).toContain(new Date('2026-12-19T10:00:00').toLocaleDateString())
    expect(option.text()).not.toContain('connector:slack')
    expect(option.text()).toContain('a1aaaaaa')
    expect(sameDay.text()).toContain('b2bbbbbb')
    expect(option.text()).not.toBe(sameDay.text())
  })

  it('keeps save and remove disabled until the target read settles, so no mutation supersedes it', async () => {
    let finishRead: (value: unknown) => void = () => {}
    call.mockImplementation(async (method: string, path: string) => {
      if (path === '/api/chat/remote-approval/accounts') return { data: { accounts: [{ id: 'sec-1', name: 'My Slack' }] } }
      if (method === 'get') return new Promise((resolve) => { finishRead = resolve })
      return data({})
    })
    const wrapper = await mountSetting()
    await wrapper.find('[data-testid="remote-approval-secret"]').setValue('sec-1')
    expect(wrapper.find('[data-testid="remote-approval-save"]').attributes('disabled')).toBeDefined()
    finishRead(data({ registered: true }))
    await flushPromises()
    expect(wrapper.find('[data-testid="remote-approval-save"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-testid="remote-approval-clear"]').attributes('disabled')).toBeUndefined()
  })

  it('shows a failed target read as unknown, never as "no target", and retries the read', async () => {
    let failRead = true
    call.mockImplementation(async (method: string, path: string) => {
      if (path === '/api/chat/remote-approval/accounts') return { data: { accounts: [{ id: 'sec-1', name: 'S' }] } }
      if (method === 'get' && failRead) throw new HttpError(503)
      return data({ registered: true })
    })
    const wrapper = await mountSetting()
    expect(wrapper.find('[data-testid="remote-approval-unknown"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="remote-approval-status"]').exists()).toBe(false)
    failRead = false
    await wrapper.find('[data-testid="remote-approval-retry"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="remote-approval-unknown"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="remote-approval-clear"]').exists()).toBe(true)
  })

  it('clears the chosen account on a session change, so Save never registers it on the new session', async () => {
    answer({})
    const wrapper = await mountSetting()
    await wrapper.find('[data-testid="remote-approval-secret"]').setValue('sec-1')
    await wrapper.setProps({ sessionId: 'sess-2' })
    await flushPromises()
    expect((wrapper.find('[data-testid="remote-approval-secret"]').element as HTMLSelectElement).value).toBe('')
    expect(wrapper.find('[data-testid="remote-approval-save"]').attributes('disabled')).toBeDefined()
  })
})
