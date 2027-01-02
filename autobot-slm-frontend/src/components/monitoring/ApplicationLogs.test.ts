// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The services on offer are the ones the server lists for the chosen node (#22159). The page used to
 * keep five names of its own: ai-stack, npu-worker and tts-worker could not be chosen anywhere, and
 * a missing file looked the same as a quiet service.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import ApplicationLogs from './ApplicationLogs.vue'

vi.mock('@/stores/fleet', () => ({
  useFleetStore: () => ({
    nodeList: [{ node_id: 'n-core', hostname: 'core' }, { node_id: 'n-ai', hostname: 'ai' }, { node_id: 'n-bare', hostname: 'bare' }],
    fetchNodes: () => Promise.resolve(),
  }),
}))

const L = en.monitoring.logViewer.appLogs
const SERVICES: Record<string, string[]> = { 'n-core': ['backend', 'celery'], 'n-ai': ['ai-stack', 'npu-worker', 'tts-worker'], 'n-bare': [] }
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

type Answer = (query: URLSearchParams) => Response | Promise<Response>
let answerServices: Answer
let answerLog: Answer
let asked: URLSearchParams[]
let wrapper: VueWrapper

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

/** One line that names what was asked for, so a line of another node or service is recognised. */
function logOf(query: URLSearchParams, more: object = {}): Response {
  const [node_id, service] = [query.get('node_id'), query.get('service')]
  const entry = { line_number: 1, timestamp: null, severity: 'ERROR', message: `line of ${service} on ${node_id}` }
  return json({ entries: [entry], total: 1, page: Number(query.get('page')), per_page: 100, node_id, service, log_available: true, ...more })
}

const field = (label: string) => {
  const id = wrapper.findAll('label').find((found) => found.text() === label)!.attributes('for')
  return wrapper.get(`[id="${id}"]`)
}
const offered = () => wrapper.get('[data-testid="app-log-service"]').findAll('option').map((option) => option.text())
const shows = (id: string) => wrapper.find(`[data-testid="${id}"]`).exists()
const last = () => asked[asked.length - 1]
const button = (text: string) => wrapper.findAll('button').find((found) => found.text() === text)!

async function choose(label: string, value: string): Promise<void> {
  await field(label).setValue(value)
  await flushPromises()
}

beforeEach(() => {
  asked = []
  answerServices = (query) => json({ node_id: query.get('node_id'), services: SERVICES[query.get('node_id')!] })
  answerLog = logOf
  vi.stubGlobal('fetch', vi.fn(async (input: unknown) => {
    const url = new URL(String(input), 'http://console.test')
    if (url.pathname.endsWith('/app-logs/services')) return answerServices(url.searchParams)
    if (!url.pathname.endsWith('/app-logs')) return json({})
    asked.push(url.searchParams)
    return answerLog(url.searchParams)
  }))
  wrapper = mount(ApplicationLogs, { global: { plugins: [i18n] } })
})

afterEach(() => {
  wrapper.unmount()
  vi.unstubAllGlobals()
})

describe('the services of a node', () => {
  it('are the ones the server lists, and the first one is read', async () => {
    expect(offered()).toEqual([])
    await choose(L.node, 'n-ai')
    expect(offered()).toEqual(SERVICES['n-ai'])
    expect(wrapper.text()).toContain('line of ai-stack on n-ai')
    await choose(L.service, 'tts-worker')
    expect(wrapper.text()).toContain('line of tts-worker on n-ai')
  })

  it('a node without any says so and asks for no log', async () => {
    await choose(L.node, 'n-core')
    await choose(L.node, 'n-bare')
    expect(wrapper.get('[data-testid="app-log-no-services"]').text()).toContain(L.noServicesTitle)
    expect(wrapper.text()).not.toContain('line of')
    expect(asked).toHaveLength(1)
  })

  it('a list that cannot be read is an error, not a node without services', async () => {
    answerServices = () => json({ detail: 'down' }, 500)
    await choose(L.node, 'n-core')
    expect(shows('app-log-services-error')).toBe(true)
    expect(shows('app-log-no-services')).toBe(false)
  })

  it.each(['services', 'log'])('a late answer with the %s of the last node changes nothing', async (late) => {
    const release: Array<() => void> = []
    const slowly = (answer: Answer): Answer => (query) => {
      if (query.get('node_id') !== 'n-core') return answer(query)
      return new Promise((resolve) => { release.push(() => resolve(answer(query) as Response)) })
    }
    if (late === 'services') answerServices = slowly(answerServices)
    else answerLog = slowly(answerLog)
    await choose(L.node, 'n-core')
    await choose(L.node, 'n-ai')
    expect(release).toHaveLength(1)
    release[0]()
    await flushPromises()
    expect(offered()).toEqual(SERVICES['n-ai'])
    expect(wrapper.text()).toContain('line of ai-stack on n-ai')
    expect(wrapper.text()).not.toContain('n-core')
  })

  it('a refresh asks for them again and keeps the one in use', async () => {
    await choose(L.node, 'n-ai')
    await choose(L.service, 'npu-worker')
    answerServices = () => json({ node_id: 'n-ai', services: ['ai-stack', 'npu-worker', 'started-since'] })
    await button(L.refresh).trigger('click')
    await flushPromises()
    expect(offered()).toContain('started-since')
    expect(last().get('service')).toBe('npu-worker')
  })
})

describe('the log of a service', () => {
  it('leaves the screen while another is read, and a late answer for it changes nothing', async () => {
    await choose(L.node, 'n-core')
    const release: Array<() => void> = []
    answerLog = (query) => new Promise((resolve) => { release.push(() => resolve(logOf(query))) })
    await choose(L.severity, 'ERROR')
    expect(wrapper.text()).not.toContain('line of')
    expect(wrapper.text()).toContain(L.loadingLogs)
    await choose(L.service, 'celery')
    release[1]()
    await flushPromises()
    release[0]()
    await flushPromises()
    expect(wrapper.text()).toContain('line of celery on n-core')
    expect(wrapper.text()).not.toContain('line of backend')
  })

  it('that became shorter than the page asked for shows its last page', async () => {
    answerLog = (query) => logOf(query, { total: 250 })
    await choose(L.node, 'n-core')
    for (let i = 0; i < 2; i++) {
      await button(L.next).trigger('click')
      await flushPromises()
    }
    expect(last().get('page')).toBe('3')
    answerLog = (query) => logOf(query, { total: 150 })
    await button(L.refresh).trigger('click')
    await flushPromises()
    expect(last().get('page')).toBe('2')
    expect(wrapper.text()).toContain('Page 2 of 2')
  })

  it('tells a time of the line itself from one of a line before it, and from none', async () => {
    const timestamp = '2026-07-23T10:00:00Z'
    answerLog = (query) => logOf(query, { total: 3, entries: [
      { line_number: 3, timestamp, timestamp_inherited: true, severity: null, message: 'a traceback line' },
      { line_number: 2, timestamp, timestamp_inherited: false, severity: 'ERROR', message: 'the failure' },
      { line_number: 1, timestamp: null, timestamp_inherited: false, severity: null, message: 'the first line' },
    ] })
    await choose(L.node, 'n-core')
    const times = wrapper.get('[data-testid="app-log-entries"]').findAll('tbody tr').map((row) => row.get('td').text())
    expect(times[1]).toMatch(/\d/)
    expect(times).toEqual([`after ${times[1]}`, times[1], '—'])
  })

  it('without a file to read says that, not that nothing was logged', async () => {
    answerLog = (query) => logOf(query, { entries: [], total: 0, log_available: false })
    await choose(L.node, 'n-core')
    expect(wrapper.get('[data-testid="app-log-unavailable"]').text()).toContain('backend')
    expect(wrapper.text()).not.toContain(L.noLogsFound)
  })

  it('with a file that holds nothing for the filters says there are no entries', async () => {
    answerLog = (query) => logOf(query, { entries: [], total: 0 })
    await choose(L.node, 'n-core')
    expect(wrapper.text()).toContain(L.noLogsFound)
    expect(shows('app-log-unavailable')).toBe(false)
  })

  it('sends the filters, keeps the hours within what the server takes, and starts at page one', async () => {
    answerLog = (query) => logOf(query, { total: 250 })
    await choose(L.node, 'n-core')
    await button(L.next).trigger('click')
    await flushPromises()
    expect(last().get('page')).toBe('2')
    await choose(L.severity, 'WARNING')
    expect(last().get('severity')).toBe('WARNING')
    expect(last().get('page')).toBe('1')
    await field(L.hours).setValue('999')
    await field(L.hours).trigger('change')
    await flushPromises()
    expect(last().get('hours')).toBe('168')
    expect((field(L.hours).element as HTMLInputElement).value).toBe('168')
  })

  it('that cannot be read shows the error and none of the old lines', async () => {
    await choose(L.node, 'n-core')
    answerLog = () => json({ detail: 'node offline' }, 503)
    await choose(L.service, 'celery')
    expect(shows('app-log-error')).toBe(true)
    expect(wrapper.text()).not.toContain('line of')
  })
})
