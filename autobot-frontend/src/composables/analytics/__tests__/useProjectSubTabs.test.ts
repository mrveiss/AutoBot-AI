// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// The tab bar of an analysed project (#3436, #22360): every child route has a tab, and one is current.

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter, type RouteLocationNormalizedLoaded } from 'vue-router'
import en from '@/i18n/locales/en.json'
import CodebaseProjectTabs from '@/components/analytics/CodebaseProjectTabs.vue'
import { routes } from '@/router'
import { PROJECT_SUB_TABS, useProjectSubTabs } from '../useProjectSubTabs'

const PAGE = { template: '<div />' }

async function bar(path: string) {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:all(.*)*', component: PAGE }] })
  await router.push(path)
  const { tabs, isOverviewTabActive } = useProjectSubTabs(router.currentRoute.value as RouteLocationNormalizedLoaded)
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const wrapper = mount(CodebaseProjectTabs, { props: { sourceId: 'src-1', tabs: tabs.value }, global: { plugins: [router, i18n] } })
  return { wrapper, isOverviewTabActive }
}

describe('project sub-tabs', () => {
  it('has a tab for every child route of the project page', () => {
    const project = routes.find((r) => r.path === '/analytics')!.children!.find((r) => r.path === 'codebase/:sourceId')!
    const children = project.children!.map((r) => r.path)
    expect(children).toContain('technical-debt')
    expect(PROJECT_SUB_TABS.map((tab) => tab.path).filter(Boolean).sort()).toEqual([...children].sort())
  })

  it('links the technical-debt page under the selected source', async () => {
    const { wrapper } = await bar('/analytics/codebase/src-1')
    const link = wrapper.findAll('a').find((a) => a.text() === en.analytics.codebase.tabs.technicalDebt)
    expect(link?.attributes('href')).toBe('/analytics/codebase/src-1/technical-debt')
  })

  it.each([
    ['/analytics/codebase/src-1', 'overview', true],
    ['/analytics/codebase/src-1/', 'overview', true],
    ['/analytics/codebase/src-1/technical-debt', 'technicalDebt', false],
    ['/analytics/codebase/src-1/evolution', 'evolution', false],
  ] as const)('%s marks one tab as the current page', async (path, key, overview) => {
    const { wrapper, isOverviewTabActive } = await bar(path)
    const current = wrapper.findAll('[aria-current="page"]').map((a) => a.text())
    expect(current).toEqual([en.analytics.codebase.tabs[key]])
    expect(isOverviewTabActive.value).toBe(overview)
  })
})
