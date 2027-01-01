// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21909: the secrets of a company are a section of /secrets, and the old company address redirects there.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

const { store, features, loaded } = vi.hoisted(() => ({
  store: { selectedCompanyId: '' },
  features: { companyOsEnabled: true },
  loaded: vi.fn(),
}))
vi.mock('@/stores/useLlcCompanyStore', () => ({ useLlcCompanyStore: () => store }))
vi.mock('@/stores/useRuntimeFeaturesStore', () => ({ useRuntimeFeaturesStore: () => features }))
vi.mock('@/views/WorkflowBuilderView.vue', () => ({ default: { render: () => null } }))
vi.mock('../CompanySecrets.vue', () => {
  loaded()
  return { default: { render: () => null } }
})

import { llcCompanyChildren } from '@/router/llcRoutes'
import { secretsSections } from '@/utils/secretsSections'
import { companySecretsLink } from '../companySecretsSection'

const Stub = { render: () => null }
const ADDRESS = '/secrets?view=company&company=c1'

describe('the company section of the Secrets page', () => {
  beforeEach(() => {
    store.selectedCompanyId = ''
    features.companyOsEnabled = true
  })

  it('is registered once by the Company OS routes, and not loaded before it is opened', () => {
    expect(secretsSections().map(({ id }) => id)).toEqual(['company'])
    expect(loaded).not.toHaveBeenCalled()
  })

  it('opens for the company in the address, or for none', () => {
    const [{ props }] = secretsSections()
    expect(props({ company: 'c1' })).toEqual({ companyId: 'c1' })
    expect(props({})).toEqual({ companyId: '' })
  })

  it('offers a tab for the selected company only', () => {
    const [{ tabQuery }] = secretsSections()
    expect(tabQuery()).toBeNull()
    store.selectedCompanyId = 'c2'
    expect(tabQuery()).toEqual({ company: 'c2' })
    features.companyOsEnabled = false
    expect(tabQuery()).toBeNull()
  })

  it('is where the former company address leads', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/secrets', name: 'secrets-manager', component: Stub },
        { path: '/llc/companies/:companyId', component: Stub, children: llcCompanyChildren },
      ],
    })
    await router.push('/llc/companies/c1/secrets')
    expect(router.currentRoute.value.fullPath).toBe(ADDRESS)
    expect(router.resolve(companySecretsLink('c1')).fullPath).toBe(ADDRESS)
    await router.push('/llc/companies/undefined/secrets') // a link built without a company: the section asks for one
    expect(router.currentRoute.value.query).toEqual({ view: 'company', company: '' })
  })
})
