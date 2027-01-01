// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24451: the sign-in page, seen before sign-in, draws its icons with the kit's components.

import { describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { BaseSpinner, ICONS } from '@autobot/ui'

const auth = vi.hoisted(() => ({ login: () => undefined, mfaPending: false, loading: false, error: null }))

vi.mock('vue-router', () => ({ useRouter: () => ({ push: () => undefined }), useRoute: () => ({ query: {} }) }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))
vi.mock('@/composables/useSsoApi', () => ({
  useSsoApi: () => ({ getActiveProviders: async () => [], loginWithLDAP: () => undefined, initiateSSOLogin: () => undefined }),
}))

import LoginView from './LoginView.vue'

async function page(loading = false) {
  auth.loading = loading
  const wrapper = mount(LoginView, { global: { mocks: { $t: (key: string) => key }, stubs: { BrandMark: true } } })
  await flushPromises()
  return wrapper
}

const paths = (wrapper: Awaited<ReturnType<typeof page>>) =>
  wrapper.findAll('svg.icon path').map((path) => path.attributes('d'))

describe('LoginView icons (#24451)', () => {
  it('draws the field icons, and the eye follows the password toggle', async () => {
    const wrapper = await page()
    expect(paths(wrapper)).toEqual([ICONS.user, ICONS.lock, ICONS.eye])
    await wrapper.get('button[aria-label="loginView.showPasswordAria"]').trigger('click')
    expect(paths(wrapper)).toEqual([ICONS.user, ICONS.lock, ICONS['eye-slash']])
  })

  it('puts a small, unlabelled spinner beside the signing-in text', async () => {
    const button = (await page(true)).get('button[type="submit"]')
    const spinner = button.getComponent(BaseSpinner)
    expect(spinner.classes()).toContain('aui-spinner--sm')
    expect(spinner.attributes('aria-hidden')).toBe('true')
    expect(button.text()).toBe('loginView.signingIn')
  })
})
