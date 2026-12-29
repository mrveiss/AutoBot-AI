// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Signing in never leads outside the app, whatever return address the login page was opened with (#21941). The form
// ignores that address today (#14080); a form that honours it has to keep these cases.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter } from 'vue-router'
import en from '@/i18n/locales/en.json'

const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { post } }))

import LoginForm from '../LoginForm.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })
const page = { template: '<p />' }

describe('LoginForm, opened with a return address', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    post.mockResolvedValue({ success: true, token: 't', user: { username: 'alice', role: 'user' } })
  })

  it.each(['https://evil.example/', '//evil.example', '/\\evil.example', 'javascript:alert(1)'])(
    'opens a page of the app after signing in, not %s',
    async (redirect) => {
      const routes = ['/login', '/chat'].map((path) => ({ path, component: page }))
      const router = createRouter({ history: createMemoryHistory(), routes })
      await router.push({ path: '/login', query: { redirect } })
      const push = vi.spyOn(router, 'push')
      const form = mount(LoginForm, { global: { plugins: [i18n, router] } })
      await form.get('#username').setValue('alice')
      await form.get('#password').setValue('secret')
      await form.get('form').trigger('submit')
      await flushPromises()
      expect(push.mock.calls).toEqual([['/chat']])
      expect(router.currentRoute.value.fullPath).toBe('/chat')
    },
  )
})
