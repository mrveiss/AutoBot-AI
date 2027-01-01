// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * What the mounted SecretsManager lists: after a reload (#24491), under each
 * filter and after the search debounce (#24445).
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

describe('SecretsManager listed credentials', () => {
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

  const reload = async (wrapper: VueWrapper, secrets: unknown[]) => {
    getSecrets.mockResolvedValue({ secrets })
    await wrapper.find('.header-actions .btn-icon').trigger('click')
    await flushPromises()
  }

  it('shows the new values after an edit and a reload, with the count unchanged (#24491)', async () => {
    const { wrapper, vm } = await mountManager()
    vm.selectedCategory = 'api_key'
    await flushPromises()
    expect(names(wrapper)).toEqual(['OpenAI Key'])

    await reload(wrapper, [{ ...SECRETS[0], name: 'Renamed Key' }, SECRETS[1], SECRETS[2]])

    expect(names(wrapper)).toEqual(['Renamed Key'])
    vm.selectedCategory = 'all'
    await flushPromises()
    expect(names(wrapper)).toEqual(['Renamed Key', 'db-password', 'old-token'])
  })

  it('shows a credential added since the last load', async () => {
    const { wrapper } = await mountManager()
    await reload(wrapper, [
      ...SECRETS,
      { id: 's4', name: 'new-key', type: 'api_key', scope: 'general' },
    ])
    expect(names(wrapper)).toEqual(['OpenAI Key', 'db-password', 'old-token', 'new-key'])
  })

  it('filters by type, by scope and by expiry', async () => {
    const { wrapper, vm } = await mountManager()
    vm.selectedCategory = 'password'
    await flushPromises()
    expect(names(wrapper)).toEqual(['db-password'])

    vm.selectedCategory = 'all'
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
})
