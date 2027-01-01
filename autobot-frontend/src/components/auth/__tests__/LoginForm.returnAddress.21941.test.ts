// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Signing in never leads outside the app, whatever return address the login page was opened with (#21941), and it
// leads back to the page named in that address when it is one of the app's (#14080).
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter } from 'vue-router'
import en from '@/i18n/locales/en.json'

const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { post } }))

import LoginForm from '../LoginForm.vue'
import { useUserStore, type UserProfile } from '@/stores/useUserStore'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })
const page = { template: '<p />' }

describe('LoginForm, opened with a return address', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    post.mockResolvedValue({ success: true, token: 't', user: { username: 'alice', role: 'user' } })
  })

  /** Open the login page with `redirect`, sign in, and say where that led. */
  async function signInFrom(redirect: string) {
    const routes = ['/login', '/chat', '/settings'].map((path) => ({ path, component: page }))
    const router = createRouter({ history: createMemoryHistory(), routes })
    await router.push({ path: '/login', query: { redirect } })
    const moved = vi.spyOn(router, 'replace') // Back must not lead to the login address again
    const form = mount(LoginForm, { global: { plugins: [i18n, router] } })
    await form.get('#username').setValue('alice')
    await form.get('#password').setValue('secret')
    await form.get('form').trigger('submit')
    await flushPromises()
    return { replaced: moved.mock.calls, at: router.currentRoute.value.fullPath }
  }

  it.each(['https://evil.example/', '//evil.example', '/\\evil.example', 'javascript:alert(1)'])(
    'opens a page of the app after signing in, not %s',
    async (redirect) => {
      expect(await signInFrom(redirect)).toEqual({ replaced: [['/chat']], at: '/chat' })
    },
  )

  it('returns to the page the person was on, with its query and hash', async () => {
    expect((await signInFrom('/settings?tab=a#b')).at).toBe('/settings?tab=a#b')
  })

  it('goes on to that page when another tab has signed in already', async () => {
    useUserStore().login({ username: 'alice' } as UserProfile, { token: 't' })
    const routes = ['/login', '/chat', '/settings'].map((path) => ({ path, component: page }))
    const router = createRouter({ history: createMemoryHistory(), routes })
    await router.push({ path: '/login', query: { redirect: '/settings' } })
    mount(LoginForm, { global: { plugins: [i18n, router] } })
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/settings')
  })
})
