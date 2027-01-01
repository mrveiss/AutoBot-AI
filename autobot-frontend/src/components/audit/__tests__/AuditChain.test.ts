// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The audit chain card shows each state of the integrity route's answer, and never "verified" for one that could not
// be read; its panel loads that answer and runs "Verify now" (#22006).

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import type { AuditChainReport } from '@/composables/useAuditApi'
import AuditChainCard from '../AuditChainCard.vue'
import AuditChainPanel from '../AuditChainPanel.vue'
import { chainReport, chainStatus, failedReport } from './auditChainReport'

const { getChainStatus, verifyChain } = vi.hoisted(() => ({ getChainStatus: vi.fn(), verifyChain: vi.fn() }))

vi.mock('@/composables/useAuditApi', () => ({ useAuditApi: () => ({ getChainStatus, verifyChain }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), info: vi.fn(), warn: vi.fn(), debug: vi.fn() }),
}))

const L = en.audit.chain
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', missingWarn: false, messages: { en } })
const global = { plugins: [i18n] }

type Wrapper = ReturnType<typeof mount>
const stateOf = (w: Wrapper) => w.find('[data-testid="audit-chain-state"]').text()
const button = (w: Wrapper, text: string) => w.findAll('button').find((b) => b.text() === text)

describe('AuditChainCard', () => {
  const notStarted = chainReport({ chain_started: false, tail_check: 'not_started', head_seq: 0 })
  const card = (props: Record<string, unknown>) => mount(AuditChainCard, { props: { status: null, ...props }, global })

  it.each([
    ['loading', { status: null, loading: true }, L.states.loading],
    ['no result', { status: chainStatus(null) }, L.states.noResult],
    ['nothing to check', { status: { last_result: notStarted, head_seq: 0 } }, L.states.empty],
    ['checked before the first entry', { status: chainStatus(notStarted) }, L.states.noResult],
    ['verified', { status: chainStatus() }, L.states.verified],
    ['only the new entries verified', { status: chainStatus(chainReport({ from_seq: 900 })) }, L.states.newVerified],
    ['fewer entries than at the last check', { status: { ...chainStatus(), head_seq: 1100 } }, L.states.shorter],
    ['failed', { status: chainStatus(failedReport()) }, L.states.failed],
    ['running', { status: chainStatus(), verifying: true }, L.states.running],
    ['unreachable', { status: null, unreachable: true }, L.states.unknown],
    ['unreachable after a good answer', { status: chainStatus(), unreachable: true }, L.states.unknown],
  ])('shows the state: %s', (_name, props, expected) => {
    expect(stateOf(card(props))).toBe(expected)
  })

  it('gives the last check, the newest entry and the entries from before the chain, which are no fault', () => {
    const text = card({ status: chainStatus() }).text()
    for (const part of [L.checkedAt, L.headSeq, L.preChain, '34']) expect(text).toContain(part)
    expect(text).not.toContain(L.tailUnknown)
  })

  it.each([
    ['rebuilt', L.tailRebuilt],
    ['unavailable', L.tailUnknown],
    ['a word the server adds later', L.tailUnknown],
  ])('does not call the chain verified when the tail check is %s', (tail_check, note) => {
    const w = card({ status: chainStatus(chainReport({ tail_check })) })
    expect(stateOf(w)).toBe(L.states.endUnchecked)
    expect(w.text()).toContain(note)
  })

  it.each([
    ['a good check', chainStatus(chainReport({ this_process_only: true }))],
    ['a check from before the first entry', { last_result: { ...notStarted, this_process_only: true }, head_seq: 0 }],
  ])('says so when only one server process has the result: %s', (_name, status) => {
    const w = card({ status })
    expect(stateOf(w)).toBe(L.states.unknown)
    expect(w.text()).toContain(L.notSharedHint)
  })

  it('still shows a fault that only one server process has found', () => {
    const w = card({ status: chainStatus({ ...failedReport(), this_process_only: true }) })
    expect(stateOf(w)).toBe(L.states.failed)
  })

  it('tells entries added outside the chain from entries that were there before it and are gone', () => {
    const label = (unchained_count: number) => {
      const findings = [{ kind: 'unchained_row', seq: 1200, detail: '' }]
      return card({ status: chainStatus(chainReport({ ok: false, findings, unchained_count })) }).find('li').text()
    }
    expect(label(35)).toContain(L.findings.unchained)
    expect(label(33)).toContain(L.findings.preChainMissing)
  })

  it('keeps showing the faults it knows, as an earlier reading, when the state cannot be read again', () => {
    const w = card({ status: chainStatus(failedReport()), unreachable: true })
    expect(stateOf(w)).toBe(L.states.unknown)
    expect(w.text()).toContain(L.unreachableOld)
    expect(w.findAll('li')).toHaveLength(2)
  })

  it('names the kind and the entry of a fault, and links only to an entry that is still stored', async () => {
    const w = card({ status: chainStatus(failedReport()) })
    const [changed, cut] = w.findAll('li')

    expect(changed.text()).toContain(L.findings.modified)
    expect(changed.text()).toContain('17')
    expect(cut.text()).toContain(L.findings.truncated)
    expect(cut.find('button').exists()).toBe(false)

    await changed.find('button').trigger('click')
    expect(w.emitted('show-entry')).toEqual([[17]])
  })

  it('shows a kind it does not know by the name the server gave it', () => {
    const report = chainReport({ ok: false, findings: [{ kind: 'constructor', seq: 3, detail: '' }], finding_counts: { constructor: 1 } })
    expect(card({ status: chainStatus(report) }).find('li').text()).toContain('constructor')
  })

  it('counts the faults it does not list', () => {
    const findings = Array.from({ length: 12 }, (_, i) => ({ kind: 'mac_invalid', seq: i + 1, detail: '' }))
    const w = card({ status: chainStatus(chainReport({ ok: false, findings, finding_counts: { mac_invalid: 300 } })) })
    expect(w.findAll('li')).toHaveLength(10)
    expect(w.text()).toContain('10 of 300')
  })
})

describe('AuditChainPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getChainStatus.mockResolvedValue(chainStatus())
  })
  const panel = async () => {
    const w = mount(AuditChainPanel, { props: { refreshTick: 0 }, global })
    await flushPromises()
    return w
  }

  it('loads on mount and again with the screen’s auto-refresh', async () => {
    const w = await panel()
    expect(stateOf(w)).toBe(L.states.verified)

    getChainStatus.mockResolvedValue(chainStatus(failedReport()))
    await w.setProps({ refreshTick: 1 })
    await flushPromises()
    expect(stateOf(w)).toBe(L.states.failed)
  })

  it('drops the reason of a refused check with the next refresh', async () => {
    verifyChain.mockRejectedValue(new HttpError(409))
    const w = await panel()
    await button(w, L.verifyNow)!.trigger('click')
    await flushPromises()
    expect(w.text()).toContain(L.errors.alreadyRunning)

    await w.setProps({ refreshTick: 1 })
    await flushPromises()
    expect(w.text()).not.toContain(L.errors.alreadyRunning)
  })

  it('shows unknown when the route cannot be read, and reads it again on request', async () => {
    getChainStatus.mockResolvedValue(null)
    const w = await panel()
    expect(stateOf(w)).toBe(L.states.unknown)

    getChainStatus.mockResolvedValue(chainStatus())
    await button(w, L.retry)!.trigger('click')
    await flushPromises()
    expect(stateOf(w)).toBe(L.states.verified)
  })

  it('verifies on request and shows the answer, not a status that was read before it', async () => {
    let readStatus = (_status: ReturnType<typeof chainStatus>) => {}
    let answer = (_report: AuditChainReport) => {}
    const w = await panel()
    getChainStatus.mockReturnValue(new Promise((resolve) => (readStatus = resolve)))
    verifyChain.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    await w.setProps({ refreshTick: 1 })
    // The button is off while a status is read, so the check is started on the card itself.
    w.findComponent(AuditChainCard).vm.$emit('verify')
    await flushPromises()
    expect(stateOf(w)).toBe(L.states.running)

    answer(failedReport())
    await flushPromises()
    readStatus(chainStatus())
    await flushPromises()
    expect(stateOf(w)).toBe(L.states.failed)
  })

  it.each([
    [403, L.errors.forbidden],
    [409, L.errors.alreadyRunning],
    [503, L.errors.cannotRun],
    [500, L.errors.noAnswer],
  ])('says why the check gave no result (%i), and reads what the server has stored', async (status, expected) => {
    verifyChain.mockRejectedValue(new HttpError(status, 'internal text of the server'))
    const w = await panel()
    getChainStatus.mockResolvedValue(chainStatus(failedReport()))
    await button(w, L.verifyNow)!.trigger('click')
    await flushPromises()

    expect(w.text()).toContain(expected)
    expect(w.text()).not.toContain('internal text of the server')
    expect(stateOf(w)).toBe(L.states.failed)
  })

  it('passes on the entry whose link was used', async () => {
    getChainStatus.mockResolvedValue(chainStatus(failedReport()))
    const w = await panel()
    await button(w, L.showEntry)!.trigger('click')
    expect(w.emitted('show-entry')).toEqual([[17]])
  })
})
