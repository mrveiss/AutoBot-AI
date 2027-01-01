// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #15765: archive, restore and delete need a company owner or admin, and the card says so.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import ProjectLifecycleActions from '../ProjectLifecycleActions.vue'

const post = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ post }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const REASON = en.llcBrowser.projects.ownerAdminOnly

function card(lifecycle_state: string, canManage: boolean, standingKnown: boolean) {
  return mount(ProjectLifecycleActions, {
    props: { project: { id: 'p1', lifecycle_state }, canManage, standingKnown },
    global: { plugins: [i18n] },
  })
}

const button = (wrapper: ReturnType<typeof card>, id: string) => wrapper.find(`[data-testid="project-${id}"]`)

describe('ProjectLifecycleActions', () => {
  beforeEach(() => post.mockReset())

  it('disables archive for a member and says why', () => {
    const wrapper = card('active', false, true)
    expect(button(wrapper, 'archive').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain(REASON)
  })

  it('disables restore and delete for a member', () => {
    const wrapper = card('archived', false, true)
    expect(button(wrapper, 'restore').attributes('disabled')).toBeDefined()
    expect(button(wrapper, 'delete').attributes('disabled')).toBeDefined()
  })

  it('claims nothing while the role is unknown', () => {
    const wrapper = card('active', false, false)
    expect(button(wrapper, 'archive').attributes('disabled')).toBeUndefined()
    expect(wrapper.text()).not.toContain(REASON)
  })

  it('leaves an owner or admin free to archive', async () => {
    post.mockResolvedValue({})
    const wrapper = card('active', true, true)
    await button(wrapper, 'archive').trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/llc/projects/p1/archive')
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })

  it.each([
    ['active', 'archive'],
    ['archived', 'restore'],
  ])('tells a 403 in words, not the server text (%s, %s)', async (state, action) => {
    post.mockRejectedValue(Object.assign(new Error('HTTP 403: raw server text'), { status: 403 }))
    const wrapper = card(state, true, false)
    await button(wrapper, action).trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(REASON)
    expect(wrapper.text()).not.toContain('raw server text')
    expect(wrapper.emitted('changed')).toBeUndefined()
  })
})
