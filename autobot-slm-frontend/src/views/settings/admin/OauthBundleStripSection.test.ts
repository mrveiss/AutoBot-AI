// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #22219 — the Data hygiene page previews which stored OAuth sign-ins hold a copy of the app's own
 * credentials: one GET when asked, counts per provider, and nothing on the section that writes.
 * The proposal it offers beside removable copies has its own spec, OauthBundleStripProposal.test.ts.
 * Transport is mocked with the shared `mockAutobotBackendClient` double, as DataHygieneView.test.ts does.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import OauthBundleStripProposal from './OauthBundleStripProposal.vue'
import OauthBundleStripSection from './OauthBundleStripSection.vue'
import { HttpError } from '@autobot/ui'
import { backendClient } from '@/testing/mockAutobotBackendClient'
import en from '@/locales/en.json'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const texts = en.dataHygiene.oauthBundles
const global = { plugins: [i18n], stubs: { OauthBundleStripProposal: true } }

const PREVIEW = {
  outcomes: {
    clean: { gitlab: 4 },
    unreadable: { unknown: 1 },
    skipped_unconfigured: { microsoft: 2 },
    stripped: { google: 3, gitlab: 1 },
  },
  bundle_ids: { clean: ['c1'], unreadable: ['bundle-9'], skipped_unconfigured: ['s1'], stripped: ['g1'] },
}

async function check(wrapper: VueWrapper): Promise<void> {
  await wrapper.get('[data-testid="oauth-bundle-check"]').trigger('click')
  await flushPromises()
}

async function mountAndCheck(): Promise<VueWrapper> {
  const wrapper = mount(OauthBundleStripSection, { global })
  await check(wrapper)
  return wrapper
}

function cells(wrapper: VueWrapper): string[][] {
  return wrapper.findAll('tbody tr').map((row) => row.findAll('td').map((cell) => cell.text()))
}

describe('OauthBundleStripSection (#22219)', () => {
  beforeEach(() => {
    backendClient.get.mockReset()
    backendClient.post.mockReset()
  })

  it('asks for nothing until somebody wants the count, because each count is recorded on every sign-in', async () => {
    const wrapper = mount(OauthBundleStripSection, { global })
    await flushPromises()

    expect(backendClient.get).not.toHaveBeenCalled()
    expect(wrapper.find('table').exists()).toBe(false)
    expect(wrapper.text()).not.toContain(texts.empty)
  })

  it('asks for the preview once and shows the counts per provider, what a clean-up would change first', async () => {
    backendClient.get.mockResolvedValue(PREVIEW)
    const wrapper = await mountAndCheck()

    expect(backendClient.get.mock.calls).toEqual([['/admin/oauth-bundle-strip', { maxRetries: 1 }]])
    expect(cells(wrapper)).toEqual([
      ['google', texts.outcomes.stripped, '3'],
      ['gitlab', texts.outcomes.stripped, '1'],
      ['microsoft', texts.outcomes.skippedUnconfigured, '2'],
      [texts.unknownProvider, texts.outcomes.unreadable, '1'],
      ['gitlab', texts.outcomes.clean, '4'],
    ])
  })

  it('names the sign-ins that could not be read', async () => {
    backendClient.get.mockResolvedValue(PREVIEW)
    const wrapper = await mountAndCheck()

    expect(wrapper.text()).toContain('bundle-9')
  })

  it('does not show the sign-ins of the last count while it counts again', async () => {
    backendClient.get.mockResolvedValueOnce(PREVIEW)
    const wrapper = await mountAndCheck()
    backendClient.get.mockReturnValueOnce(new Promise(() => {}))

    await check(wrapper)

    expect(wrapper.text()).not.toContain('bundle-9')
    expect(wrapper.text()).toContain(texts.loading)
  })

  it('shows an outcome it does not know under its own name', async () => {
    backendClient.get.mockResolvedValue({ outcomes: { brand_new: { google: 1 } }, bundle_ids: { brand_new: ['x'] } })
    const wrapper = await mountAndCheck()

    expect(cells(wrapper)).toEqual([['google', 'brand_new', '1']])
  })

  it('says so when no sign-ins are stored', async () => {
    backendClient.get.mockResolvedValue({ outcomes: {}, bundle_ids: {} })
    const wrapper = await mountAndCheck()

    expect(wrapper.text()).toContain(texts.empty)
  })

  it('shows a failed check in place of the older counts, and never as "none stored"', async () => {
    backendClient.get.mockResolvedValueOnce(PREVIEW)
    const wrapper = await mountAndCheck()
    backendClient.get.mockRejectedValueOnce(new HttpError(403, 'Forbidden', { detail: 'admin only' }))

    await check(wrapper)

    expect(wrapper.text()).toContain('admin only')
    expect(wrapper.text()).not.toContain(texts.empty)
    expect(wrapper.find('table').exists()).toBe(false)
  })

  it('offers the proposal only where a copy can be removed (#24102)', async () => {
    backendClient.get.mockResolvedValueOnce(PREVIEW)
    const wrapper = await mountAndCheck()
    const offered = () => wrapper.find('oauth-bundle-strip-proposal-stub').exists()
    expect(offered()).toBe(true)

    backendClient.get.mockResolvedValueOnce({ outcomes: { clean: { google: 3 }, stripped: { gitlab: 0 } }, bundle_ids: {} })
    await check(wrapper)
    expect(offered()).toBe(false)
  })

  it('keeps the approval that was created over a new count, so it is not proposed twice (#24102)', async () => {
    backendClient.get.mockResolvedValue(PREVIEW)
    const wrapper = await mountAndCheck()
    wrapper.getComponent(OauthBundleStripProposal).vm.$emit('update:approvalId', 'appr-7')

    await check(wrapper)
    expect(backendClient.get).toHaveBeenCalledTimes(2)
    expect(wrapper.getComponent(OauthBundleStripProposal).props('approvalId')).toBe('appr-7')
  })

  it('does not count again while the proposal is being sent (#24102)', async () => {
    backendClient.get.mockResolvedValue(PREVIEW)
    const wrapper = await mountAndCheck()
    const proposal = wrapper.getComponent(OauthBundleStripProposal)
    const button = wrapper.get('[data-testid="oauth-bundle-check"]')

    proposal.vm.$emit('update:proposing', true)
    await flushPromises()
    expect(button.attributes('disabled')).toBeDefined()

    proposal.vm.$emit('update:proposing', false)
    await flushPromises()
    expect(button.attributes('disabled')).toBeUndefined()
  })

  it('writes nothing: its only button reads the preview again', async () => {
    backendClient.get.mockResolvedValue(PREVIEW)
    const wrapper = await mountAndCheck()

    const buttons = wrapper.findAll('button')
    expect(buttons).toHaveLength(1)
    await buttons[0]!.trigger('click')
    await flushPromises()

    expect(backendClient.get).toHaveBeenCalledTimes(2)
    for (const write of [backendClient.post, backendClient.put, backendClient.patch, backendClient.delete]) {
      expect(write).not.toHaveBeenCalled()
    }
  })
})
