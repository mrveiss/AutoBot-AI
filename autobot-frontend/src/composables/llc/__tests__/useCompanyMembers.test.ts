// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #19960: overlapping reloads in one company land newest-first, and a reload keeps the rows.

import { describe, it, expect, vi } from 'vitest'
import { defineComponent, h, ref } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { useCompanyMembers, rolesToOffer, isMembersEnvelope, type MembersApi } from '../useCompanyMembers'

vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const row = (name: string) => ({ user_id: name, display_name: name, role: 'member' })
// The response: rows, and the viewer's standing once beside them (#21096).
const reply = (rows: unknown[], can = false, grantable: string[] = []) => ({
  members: rows,
  viewer_role: null,
  viewer_can_manage: can,
  viewer_grantable_roles: grantable,
})

function deferred<T>() {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((r) => (resolve = r))
  return { promise, resolve }
}

function setup(get: MembersApi['get']) {
  let api!: ReturnType<typeof useCompanyMembers>
  const api0 = { get, patch: vi.fn(), delete: vi.fn() } as unknown as MembersApi
  mount(
    defineComponent({
      setup() {
        api = useCompanyMembers(api0, () => 'co1')
        return () => h('div')
      },
    }),
    { global: { plugins: [i18n] } },
  )
  return api
}

describe('useCompanyMembers load ordering', () => {
  it('lets only the newest of two overlapping loads land', async () => {
    const first = deferred<unknown>()
    const second = deferred<unknown>()
    const get = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    const api = setup(get as unknown as MembersApi['get'])
    const a = api.load()
    const b = api.load()
    second.resolve(reply([row('new')]))
    await b
    first.resolve(reply([row('old')]))
    await a
    expect(api.members.value.map((m) => m.user_id)).toEqual(['new'])
    expect(api.isLoading.value).toBe(false)
  })

  it('does not show the loading state when rows are already there', async () => {
    const get = vi.fn().mockResolvedValueOnce(reply([row('x')])).mockReturnValueOnce(new Promise(() => undefined))
    const api = setup(get as unknown as MembersApi['get'])
    await api.load()
    void api.load()
    expect(api.isLoading.value).toBe(false)
    expect(api.members.value).toHaveLength(1)
  })
})

describe('rolesToOffer', () => {
  it('offers the grantable roles, and nothing when no standing is known', () => {
    expect(rolesToOffer(['owner', 'admin'], ['admin'], true)).toEqual(['admin'])
    expect(rolesToOffer(['owner', 'admin'], [], true)).toEqual([])
    expect(rolesToOffer(['owner', 'admin'], [], false)).toEqual([])
  })
})

describe('useCompanyMembers viewerCanManage (#20542, #21096)', () => {
  it.each([[true, true], [false, false]])('reads the server flag %s as %s', async (flag, expected) => {
    const api = setup(vi.fn().mockResolvedValue(reply([row('a')], flag)) as unknown as MembersApi['get'])
    await api.load()
    expect(api.viewerCanManage.value).toBe(expected)
  })

  it.each([['owner', true], ['admin', true], ['lead', false], ['member', false], [null, false]])(
    'viewer role %s: company admin %s, whatever a platform admin may manage (#21143)', async (role, expected) => {
      const api = setup(vi.fn().mockResolvedValue({ ...reply([], true), viewer_role: role }) as unknown as MembersApi['get'])
      await api.load()
      expect(api.viewerIsCompanyAdmin.value).toBe(expected)
      expect(api.viewerCanManage.value).toBe(true)
    })

  it('is true for a platform admin on a company with no member rows', async () => {
    const api = setup(vi.fn().mockResolvedValue(reply([], true, ['owner', 'admin'])) as unknown as MembersApi['get'])
    await api.load()
    expect(api.members.value).toEqual([])
    expect(api.viewerCanManage.value).toBe(true)
    expect(api.standingKnown.value).toBe(true)
    expect(api.grantableRoles.value).toEqual(['owner', 'admin'])
  })

  it('is false, and the standing unknown, before any load and after a failed one', async () => {
    const api = setup(vi.fn().mockRejectedValue(new Error('HTTP 503')) as unknown as MembersApi['get'])
    expect(api.viewerCanManage.value).toBe(false)
    expect(api.standingKnown.value).toBe(false)
    await api.load()
    expect(api.viewerCanManage.value).toBe(false)
    expect(api.standingKnown.value).toBe(false)
  })

  it('reads an old array-shaped reply as a failed load: no throw, standing unknown, error shown', async () => {
    const api = setup(vi.fn().mockResolvedValue([row('a')]) as unknown as MembersApi['get'])
    await expect(api.load()).resolves.toBeUndefined()
    expect(api.members.value).toEqual([])
    expect(api.viewerCanManage.value).toBe(false)
    expect(api.standingKnown.value).toBe(false)
    expect(api.errorMessage.value).toBe(en.llcMembers.loadError)
  })
})

describe('isMembersEnvelope (#21096)', () => {
  it.each([[reply([]), true], [[row('a')], false], [null, false], [undefined, false], [{ members: 'x' }, false]])('%j -> %s', (v, ok) => {
    expect(isMembersEnvelope(v)).toBe(ok)
  })
})

describe('useCompanyMembers failed reload (#21096)', () => {
  it('keeps the last rows on a failed reload but withholds the standing', async () => {
    const get = vi.fn().mockResolvedValueOnce(reply([row('a')], true, ['admin'])).mockRejectedValueOnce(new Error('HTTP 503'))
    const api = setup(get as unknown as MembersApi['get'])
    await api.load()
    expect(api.standingKnown.value).toBe(true)
    await api.load()
    expect(api.members.value.map((m) => m.user_id)).toEqual(['a'])
    expect(api.standingKnown.value).toBe(false)
    expect(api.viewerCanManage.value).toBe(false)
    expect(api.grantableRoles.value).toEqual([])
    expect(api.errorMessage.value).toBe(en.llcMembers.loadError)
  })

  it('shows no rows after a failed FIRST load', async () => {
    const api = setup(vi.fn().mockRejectedValue(new Error('HTTP 503')) as unknown as MembersApi['get'])
    await api.load()
    expect(api.members.value).toEqual([])
    expect(api.errorMessage.value).toBe(en.llcMembers.loadError)
  })
})

describe('useCompanyMembers standing across a company switch', () => {
  it('resets, ignores the old company\'s late reply, then loads the new standing', async () => {
    const late = deferred<unknown>()
    const next = deferred<unknown>()
    const get = vi.fn().mockResolvedValueOnce(reply([row('a')], true, ['owner']))
    const id = ref('coA')
    let api!: ReturnType<typeof useCompanyMembers>
    const api0 = { get, patch: vi.fn(), delete: vi.fn() } as unknown as MembersApi
    mount(
      defineComponent({
        setup() {
          api = useCompanyMembers(api0, () => id.value)
          return () => h('div')
        },
      }),
      { global: { plugins: [i18n] } },
    )
    await api.load()
    expect(api.viewerCanManage.value).toBe(true)
    expect(api.standingKnown.value).toBe(true)
    // A reload of A is still in flight when the route moves to B.
    get.mockReturnValueOnce(late.promise)
    const stale = api.load()
    get.mockReturnValueOnce(next.promise)
    id.value = 'coB'
    await flushPromises()
    expect(api.viewerCanManage.value).toBe(false)
    expect(api.standingKnown.value).toBe(false)
    late.resolve(reply([row('old')], true, ['owner']))
    await stale
    expect(api.viewerCanManage.value).toBe(false)
    expect(api.standingKnown.value).toBe(false)
    expect(api.members.value).toEqual([])
    next.resolve(reply([row('b')], false, []))
    await flushPromises()
    expect(api.viewerCanManage.value).toBe(false)
    expect(api.standingKnown.value).toBe(true)
    expect(api.members.value.map((m) => m.user_id)).toEqual(['b'])
  })
})

describe('useCompanyMembers stale standing (#21096)', () => {
  it('refuses changeRole and removeMember after a failed reload, and allows them after a good one', async () => {
    const get = vi.fn().mockResolvedValueOnce(reply([row('a')], true, ['member', 'admin']))
    const api0 = { get, patch: vi.fn().mockResolvedValue({}), delete: vi.fn().mockResolvedValue({}) }
    let api!: ReturnType<typeof useCompanyMembers>
    mount(
      defineComponent({
        setup() {
          api = useCompanyMembers(api0 as unknown as MembersApi, () => 'co1')
          return () => h('div')
        },
      }),
      { global: { plugins: [i18n] } },
    )
    await api.load()
    expect(api.standingKnown.value).toBe(true)
    // The reload fails: the rows stay, the standing is gone.
    get.mockRejectedValueOnce(new Error('boom'))
    await api.load()
    expect(api.members.value).toHaveLength(1)
    expect(api.standingKnown.value).toBe(false)
    expect(await api.changeRole(api.members.value[0], 'admin')).toBe(false)
    await api.removeMember(api.members.value[0])
    expect(api0.patch).not.toHaveBeenCalled()
    expect(api0.delete).not.toHaveBeenCalled()
    // A good reload restores the standing and the actions go through.
    get.mockResolvedValue(reply([row('a')], true, ['member', 'admin']))
    await api.load()
    expect(await api.changeRole(api.members.value[0], 'admin')).toBe(true)
    await api.removeMember(api.members.value[0])
    expect(api0.patch).toHaveBeenCalledTimes(1)
    expect(api0.delete).toHaveBeenCalledTimes(1)
  })
})
