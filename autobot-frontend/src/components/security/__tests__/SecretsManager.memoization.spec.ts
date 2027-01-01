// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The memoised filteredSecrets of the mounted SecretsManager (#24445): what each
 * filter returns, when a cached list is reused and when the cache is emptied.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

const getSecrets = vi.fn()
const getSecretsStats = vi.fn()

vi.mock('@/utils/SecretsApiClient', () => ({
  secretsApiClient: {
    getSecrets: (...args: unknown[]) => getSecrets(...args),
    getSecretsStats: (...args: unknown[]) => getSecretsStats(...args),
  },
}))
// The real module stays (infraHostToSecret is a pure mapper); only its network calls are faked.
vi.mock('@/composables/security/useSecretsInfraApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/composables/security/useSecretsInfraApi')>()),
  useSecretsInfraApi: () => ({
    fetchInfraHosts: () => Promise.resolve({ hosts: [] }),
    fetchSecretsUsage: () => Promise.resolve({}),
    deleteInfraHost: () => Promise.resolve(),
  }),
}))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ isAdmin: false }) }))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => ({ currentSessionId: null }) }))

import SecretsManager from '../SecretsManager.vue'

const i18n = createI18n({
  legacy: false,
  locale: 'en',
  messages: { en: {} },
  missingWarn: false,
  fallbackWarn: false,
})

const SECRETS = [
  {
    id: 's1',
    name: 'OpenAI Key',
    type: 'api_key',
    scope: 'general',
    description: 'model access',
    tags: ['prod'],
  },
  {
    id: 's2',
    name: 'db-password',
    type: 'password',
    scope: 'chat',
    description: 'staging database',
    tags: ['dev'],
  },
  {
    id: 's3',
    name: 'old-token',
    type: 'token',
    scope: 'general',
    description: 'retired',
    tags: [],
    expires_at: '2000-01-01T00:00:00Z',
  },
]

type ManagerVm = {
  selectedCategory: string
  selectedScope: string
  showExpiredOnly: boolean
  searchQuery: string
  filteredSecrets: Array<{ name: string }>
}

async function mountManager() {
  const wrapper = mount(SecretsManager, {
    global: {
      plugins: [i18n],
      stubs: {
        Icon: true,
        EmptyState: true,
        LoadingSpinner: true,
        ShareSecretDialog: true,
        BaseModal: true,
      },
    },
  })
  await flushPromises()
  return { wrapper, vm: wrapper.vm as unknown as ManagerVm }
}

const names = (wrapper: VueWrapper) => wrapper.findAll('.credential-card h4').map((h) => h.text())

describe('SecretsManager filteredSecrets memoisation', () => {
  beforeEach(() => {
    getSecrets.mockResolvedValue({ secrets: SECRETS })
    getSecretsStats.mockResolvedValue({
      total_secrets: 3,
      expired_count: 1,
      by_type: {},
      by_scope: {},
    })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('returns the same list again for filter values it has seen', async () => {
    const { wrapper, vm } = await mountManager()
    vm.selectedCategory = 'api_key'
    await flushPromises()
    const first = vm.filteredSecrets
    expect(names(wrapper)).toEqual(['OpenAI Key'])

    vm.selectedCategory = 'password'
    await flushPromises()
    expect(names(wrapper)).toEqual(['db-password'])

    vm.selectedCategory = 'api_key'
    await flushPromises()
    expect(vm.filteredSecrets).toBe(first)
  })

  it('filters by scope and by expiry, each with its own cached list', async () => {
    const { wrapper, vm } = await mountManager()
    vm.selectedScope = 'general'
    await flushPromises()
    expect(names(wrapper)).toEqual(['OpenAI Key', 'old-token'])

    vm.selectedScope = 'chat'
    await flushPromises()
    expect(names(wrapper)).toEqual(['db-password'])

    vm.selectedScope = ''
    vm.showExpiredOnly = true
    await flushPromises()
    expect(names(wrapper)).toEqual(['old-token'])
  })

  it('searches name, description and tags only after the 300 ms debounce', async () => {
    const { wrapper, vm } = await mountManager()
    vi.useFakeTimers()
    const search = async (text: string) => {
      vm.searchQuery = text
      await wrapper.vm.$nextTick()
      await vi.advanceTimersByTimeAsync(300)
    }

    vm.searchQuery = 'openai'
    await wrapper.vm.$nextTick()
    await vi.advanceTimersByTimeAsync(299)
    expect(names(wrapper)).toHaveLength(3)
    await vi.advanceTimersByTimeAsync(1)
    expect(names(wrapper)).toEqual(['OpenAI Key'])

    await search('staging')
    expect(names(wrapper)).toEqual(['db-password'])
    await search('prod')
    expect(names(wrapper)).toEqual(['OpenAI Key'])
  })

  it('does not reuse a list once the number of secrets has changed', async () => {
    const { wrapper } = await mountManager()
    expect(names(wrapper)).toHaveLength(3)

    getSecrets.mockResolvedValue({
      secrets: [...SECRETS, { id: 's4', name: 'new-key', type: 'api_key', scope: 'general' }],
    })
    await wrapper.find('.header-actions .btn-icon').trigger('click')
    await flushPromises()

    expect(names(wrapper)).toContain('new-key')
    expect(names(wrapper)).toHaveLength(4)
  })

  it('empties the cache once it holds more than 50 lists', async () => {
    const { vm } = await mountManager()
    vm.selectedCategory = 'api_key'
    const first = vm.filteredSecrets

    for (let i = 0; i < 50; i++) {
      vm.selectedScope = `scope-${i}`
      // Reading the computed is what computes, and so caches, a list.
      expect(vm.filteredSecrets).toHaveLength(0)
    }
    vm.selectedScope = ''

    expect(vm.filteredSecrets).not.toBe(first)
    expect(vm.filteredSecrets).toEqual(first)
  })
})
