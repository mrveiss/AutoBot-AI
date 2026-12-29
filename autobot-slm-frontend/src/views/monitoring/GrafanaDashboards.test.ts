// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The Dashboards tab shows what Grafana lists (#22158). It used to keep its own list of ids that
 * Grafana does not know: every "Open in Grafana" link was a 404, two embeds asked for
 * `/d/undefined`, and 7 of the 15 provisioned dashboards could not be reached at all.
 */
import { readFileSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import GrafanaDashboards from './GrafanaDashboards.vue'
import GrafanaDashboard from '@/components/monitoring/GrafanaDashboard.vue'
import { GRAFANA_DASHBOARD_TAG, GRAFANA_FIRST_DASHBOARD_UID, GRAFANA_TIMEOUT_MS } from '@/constants/monitoring'
import { useSlmTheme } from '@/composables/useSlmTheme'
import en from '@/locales/en.json'

const PROVISIONED = resolve(__dirname, '../../../../autobot-infrastructure/shared/config/grafana/dashboards')
const L = en.monitoring.grafanaDashboards
const E = en.monitoring.grafanaDashboard

interface Provisioned { uid: string; title: string; tags: string[] }
const provisioned: Provisioned[] = readdirSync(PROVISIONED)
  .filter((name) => name.endsWith('.json'))
  .map((name) => {
    const file = JSON.parse(readFileSync(resolve(PROVISIONED, name), 'utf-8'))
    return file.dashboard ?? file
  })

/** What Grafana's search answers for the dashboards it was provisioned with. */
const listed = provisioned.map(({ uid, title, tags }) => ({ uid, title, tags, type: 'dash-db' }))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
let fetchMock: ReturnType<typeof vi.fn>
let wrapper: VueWrapper | undefined

function answer(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

async function open(): Promise<void> {
  wrapper = mount(GrafanaDashboards, { global: { plugins: [i18n] } })
  await flushPromises()
}

const rows = () => wrapper!.findAll('[data-testid="grafana-dashboard"]')
const embedded = () => new URL(wrapper!.get('iframe').attributes('src')!, 'http://console.test')
const linked = () => wrapper!.get('[data-testid="open-in-grafana"]').attributes('href')

beforeEach(() => {
  fetchMock = vi.fn(async () => answer(listed))
  vi.stubGlobal('fetch', fetchMock)
  useSlmTheme().set('light')
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  vi.useRealTimers()
  vi.unstubAllGlobals()
  useSlmTheme().set('light')
})

describe('the list comes from Grafana', () => {
  it('asks for the dashboards that carry the AutoBot tag', async () => {
    await open()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const asked = new URL(String(fetchMock.mock.calls[0][0]), 'http://console.test')
    expect(asked.pathname).toBe('/grafana/api/search')
    expect(asked.searchParams.get('tag')).toBe(GRAFANA_DASHBOARD_TAG)
    expect(asked.searchParams.get('type')).toBe('dash-db')
  })

  it('every provisioned dashboard has the uid and the tag it is found by', () => {
    expect(provisioned.length).toBeGreaterThan(0)
    for (const dashboard of provisioned) {
      expect(dashboard.uid, dashboard.title).toBeTruthy()
      expect(dashboard.tags, dashboard.title).toContain(GRAFANA_DASHBOARD_TAG)
    }
    expect(provisioned.map((dashboard) => dashboard.uid)).toContain(GRAFANA_FIRST_DASHBOARD_UID)
  })

  it('a dashboard the console has never heard of is shown by its own title', async () => {
    fetchMock.mockImplementation(async () => answer([{ uid: 'new-one', title: 'Brand new', tags: ['autobot', 'fresh'] }]))
    await open()
    expect(rows().map((row) => row.text())).toEqual(['Brand newfresh'])
    expect(embedded().pathname).toBe('/grafana/d/new-one')
  })

  it('a result without a uid is left out, since nothing could open it', async () => {
    fetchMock.mockImplementation(async () => answer([{ title: 'No uid' }, null, { uid: 'ok', title: 'Fine' }]))
    await open()
    expect(rows().map((row) => row.text())).toEqual(['Fine'])
  })

  it('the category filter offers the tags Grafana reports', async () => {
    await open()
    await wrapper!.get('select').setValue('redis')
    expect(rows().map((row) => row.text())).toEqual([expect.stringContaining('AutoBot Redis Performance')])
  })

  it('a category without the open dashboard opens its first one, so what is open is always marked', async () => {
    await open()
    await wrapper!.get('select').setValue('redis')
    expect(rows().map((row) => row.attributes('aria-pressed'))).toEqual(['true'])
    expect(embedded().pathname).toBe('/grafana/d/autobot-redis')
    expect(linked()).toBe('/grafana/d/autobot-redis')
    await wrapper!.get('select').setValue('')
    expect(linked()).toBe('/grafana/d/autobot-redis') // still listed, so it stays
  })
})

describe('both addresses use the uid', () => {
  it('for every provisioned dashboard', async () => {
    await open()
    expect(rows()).toHaveLength(provisioned.length)
    for (const [index, { uid }] of provisioned.entries()) {
      await rows()[index].trigger('click')
      expect(embedded().pathname).toBe(`/grafana/d/${uid}`)
      expect(linked()).toBe(`/grafana/d/${uid}`)
      expect(wrapper!.html()).not.toContain('undefined')
    }
  })

  it('and no organisation: the list came from the one of the session, so its dashboards are opened there', async () => {
    await open()
    expect(String(fetchMock.mock.calls[0][0])).not.toContain('orgId')
    expect(embedded().searchParams.has('orgId')).toBe(false)
    expect(linked()).not.toContain('orgId')
  })

  it('opens the configured dashboard first', async () => {
    await open()
    expect(linked()).toBe(`/grafana/d/${GRAFANA_FIRST_DASHBOARD_UID}`)
  })
})

describe('when there is no list', () => {
  it('Grafana refuses: says so, offers no link, and a retry reads it again', async () => {
    fetchMock.mockImplementationOnce(async () => answer({ message: 'Unauthorized' }, 401))
    await open()
    expect(wrapper!.get('[data-testid="grafana-unreadable"]').text()).toContain(L.unreadableTitle)
    expect(wrapper!.find('iframe').exists()).toBe(false)
    expect(wrapper!.find('[data-testid="open-in-grafana"]').exists()).toBe(false)
    await wrapper!.get('[data-testid="grafana-unreadable"] button').trigger('click')
    await flushPromises()
    expect(rows()).toHaveLength(provisioned.length)
  })

  it('an answer that is not a list is a failure, not an empty list', async () => {
    fetchMock.mockImplementation(async () => answer({}))
    await open()
    expect(wrapper!.find('[data-testid="grafana-unreadable"]').exists()).toBe(true)
    expect(wrapper!.find('[data-testid="grafana-empty"]').exists()).toBe(false)
  })

  it('an empty list says there are none', async () => {
    fetchMock.mockImplementation(async () => answer([]))
    await open()
    expect(wrapper!.get('[data-testid="grafana-empty"]').text()).toContain(L.emptyTitle)
    expect(wrapper!.find('[data-testid="grafana-unreadable"]').exists()).toBe(false)
  })
})

describe('the embedded dashboard', () => {
  it('follows the theme of the console', async () => {
    await open()
    expect(embedded().searchParams.get('theme')).toBe('light')
    useSlmTheme().set('dark')
    await flushPromises()
    expect(embedded().searchParams.get('theme')).toBe('dark')
    useSlmTheme().set('contrast')
    await flushPromises()
    expect(embedded().searchParams.get('theme')).toBe('light')
  })

  it('says so when Grafana takes too long, and a retry asks again', async () => {
    vi.useFakeTimers()
    wrapper = mount(GrafanaDashboard, { props: { uid: 'autobot-redis', title: 'Redis' }, global: { plugins: [i18n] } })
    const first = wrapper!.get('iframe').element
    await vi.advanceTimersByTimeAsync(GRAFANA_TIMEOUT_MS)
    expect(wrapper!.text()).toContain(E.tooSlow)
    await wrapper!.findAll('button').find((button) => button.text() === E.retry)!.trigger('click')
    expect(wrapper!.text()).not.toContain(E.tooSlow)
    expect(wrapper!.get('iframe').element).not.toBe(first)
    await wrapper!.get('iframe').trigger('load')
    await vi.advanceTimersByTimeAsync(GRAFANA_TIMEOUT_MS)
    expect(wrapper!.text()).not.toContain(E.tooSlow)
  })

  it('shows a page that comes after the timeout, without reporting the failed attempt as loaded too', async () => {
    vi.useFakeTimers()
    wrapper = mount(GrafanaDashboard, { props: { uid: 'autobot-redis', title: 'Redis' }, global: { plugins: [i18n] } })
    await vi.advanceTimersByTimeAsync(GRAFANA_TIMEOUT_MS)
    await wrapper!.get('iframe').trigger('load')
    expect(wrapper!.text()).not.toContain(E.tooSlow)
    expect(wrapper!.get('iframe').attributes('style')).not.toContain('display: none')
    expect(wrapper!.emitted('error')).toEqual([[E.tooSlow]])
    expect(wrapper!.emitted('load')).toBeUndefined()
  })

  it('a configured range or rate outside the usual ones can be chosen again', async () => {
    wrapper = mount(GrafanaDashboard, {
      props: { uid: 'autobot-redis', title: 'Redis', timeRange: 'now-3h', refresh: '45s' }, global: { plugins: [i18n] },
    })
    for (const [label, configured, other, key] of [
      [E.timeRange, 'now-3h', 'now-7d', 'from'], [E.refreshRate, '45s', '1m', 'refresh'],
    ]) {
      const choice = wrapper!.get(`[aria-label="${label}"]`)
      await choice.setValue(other)
      expect(embedded().searchParams.get(key)).toBe(other)
      await choice.setValue(configured)
      expect(embedded().searchParams.get(key)).toBe(configured)
    }
  })

  it('keeps its controls while it loads, so a choice does not lose the focus', async () => {
    wrapper = mount(GrafanaDashboard, {
      props: { uid: 'autobot-redis', title: 'Redis' }, attachTo: document.body, global: { plugins: [i18n] },
    })
    await wrapper!.get('iframe').trigger('load')
    const range = wrapper!.get(`[aria-label="${E.timeRange}"]`)
    ;(range.element as HTMLSelectElement).focus()
    await range.setValue('now-7d')
    expect(embedded().searchParams.get('from')).toBe('now-7d')
    expect(wrapper!.find('[role="status"]').exists()).toBe(true) // loading again
    expect(document.activeElement).toBe(range.element)
  })

  it('another dashboard shows as loading until it has loaded', async () => {
    wrapper = mount(GrafanaDashboard, { props: { uid: 'autobot-redis', title: 'Redis' }, global: { plugins: [i18n] } })
    await wrapper!.get('iframe').trigger('load')
    expect(wrapper!.find('[role="status"]').exists()).toBe(false)
    await wrapper!.setProps({ uid: 'autobot-errors', title: 'Errors' })
    expect(wrapper!.get('[role="status"]').text()).toContain('Errors')
  })
})
