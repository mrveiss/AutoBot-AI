// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #24102 — the removal of old OAuth credential copies is proposed from the Data hygiene page, with a
 * backup of the secrets store chosen from those the server would accept.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseSelectMenu, HttpError } from '@autobot/ui'
import OauthBundleStripProposal from './OauthBundleStripProposal.vue'
import { backendClient } from '@/testing/mockAutobotBackendClient'
import en from '@/locales/en.json'

const getBackups = vi.hoisted(() => vi.fn())
const getSecretsBackupRules = vi.hoisted(() => vi.fn())

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)
vi.mock('@/composables/useSlmApi', () => ({ useSlmApi: () => ({ getBackups }) }))
vi.mock('@/composables/useBackupRecordsApi', () => ({
  useBackupRecordsApi: () => ({ getSecretsBackupRules }),
}))
vi.mock('@/composables/useTimezone', () => ({ formatFleetDateTime: (d: string) => d }))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const texts = en.dataHygiene.oauthBundles.proposal
const RouterLinkStub = { props: ['to'], template: '<a class="rl"><slot /></a>' }

const HOUR = 3_600_000
const TOLERANCE_S = 120
/** The server's clock may be ahead of the browser's by *aheadMs*. */
const rules = (aheadMs = 0) => ({
  node_roles: ['backend'],
  clock_skew_tolerance_s: TOLERANCE_S,
  server_time: new Date(Date.now() + aheadMs).toISOString(),
})
const backup = (id: string, hoursOld: number) => ({
  backup_id: id,
  service_type: 'secrets',
  status: 'completed',
  completed_at: new Date(Date.now() - hoursOld * HOUR).toISOString(),
})

async function mountProposal(props: { approvalId?: string } = {}): Promise<VueWrapper> {
  const wrapper = mount(OauthBundleStripProposal, {
    props,
    global: { plugins: [i18n], stubs: { 'router-link': RouterLinkStub } },
  })
  await flushPromises()
  return wrapper
}

async function propose(wrapper: VueWrapper): Promise<void> {
  await wrapper.get('[data-testid="oauth-bundle-propose"]').trigger('click')
  await flushPromises()
}

describe('OauthBundleStripProposal (#24102)', () => {
  beforeEach(() => {
    getBackups.mockReset().mockResolvedValue([backup('backup-new-00001', 1), backup('backup-mid-00002', 20)])
    getSecretsBackupRules.mockReset().mockImplementation(async () => rules())
    backendClient.get.mockReset()
    backendClient.post.mockReset().mockResolvedValue({ approval_id: 'appr-7', status: 'pending', action: 'strip' })
  })

  it('says that nothing changes before a person approves, and writes nothing by being shown', async () => {
    const wrapper = await mountProposal()

    expect(wrapper.text()).toContain('Nothing changes until a person approves it')
    expect(getBackups.mock.calls).toEqual([[{ service_type: 'secrets', status: 'completed' }]])
    expect(backendClient.post).not.toHaveBeenCalled()
  })

  it('proposes with the newest backup and shows the approval that was created', async () => {
    const wrapper = await mountProposal()
    await propose(wrapper)

    expect(backendClient.post.mock.calls).toEqual([
      ['/admin/oauth-bundle-strip/requests', { backup_reference: 'backup-new-00001' }],
    ])
    expect(wrapper.get('[role="status"]').text()).toContain('appr-7')
    expect(wrapper.find('[data-testid="oauth-bundle-propose"]').exists()).toBe(false)
  })

  it('proposes with another backup when that one is chosen, and lists none that is too old', async () => {
    getBackups.mockResolvedValue([backup('backup-new-00001', 1), backup('backup-mid-00002', 20), backup('old', 25)])
    const wrapper = await mountProposal()
    const menu = wrapper.getComponent(BaseSelectMenu)
    expect(menu.props('options').map((option) => option.value)).toEqual(['backup-new-00001', 'backup-mid-00002'])

    menu.vm.$emit('update:modelValue', 'backup-mid-00002')
    await propose(wrapper)

    expect(backendClient.post.mock.calls[0]![1]).toEqual({ backup_reference: 'backup-mid-00002' })
  })

  it.each([
    ['there is none', [], texts.backupMissing],
    ['the only one is too old', [backup('old', 25)], texts.backupTooOld.replace('{hours}', '24')],
    ['the only one names no time', [{ ...backup('odd', 1), completed_at: null }], texts.backupTooOld.replace('{hours}', '24')],
  ])('points to the Backups page when %s', async (_case, found, message) => {
    getBackups.mockResolvedValue(found)
    const wrapper = await mountProposal()

    expect(wrapper.text()).toContain(message)
    expect(wrapper.getComponent(RouterLinkStub).props('to')).toEqual({ name: 'backups' })
    expect(wrapper.find('[data-testid="oauth-bundle-propose"]').exists()).toBe(false)
  })

  it('looks for a backup again without another count', async () => {
    getBackups.mockResolvedValueOnce([])
    const wrapper = await mountProposal()
    await wrapper.findAll('button').find((button) => button.text() === texts.lookAgain)!.trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="oauth-bundle-propose"]').exists()).toBe(true)
    expect(backendClient.get).not.toHaveBeenCalled()
  })

  it('offers nothing where an approval was created before', async () => {
    const wrapper = await mountProposal({ approvalId: 'appr-3' })
    expect(wrapper.get('[role="status"]').text()).toContain('appr-3')
    expect(wrapper.find('[data-testid="oauth-bundle-propose"]').exists()).toBe(false)
  })

  it('shows why a proposal was refused and lets it be sent again', async () => {
    backendClient.post.mockRejectedValueOnce(new HttpError(403, undefined, { detail: 'admin only' }))
    const wrapper = await mountProposal()
    await propose(wrapper)
    expect(wrapper.text()).toContain('admin only')
    expect(wrapper.text()).not.toContain('appr-7')

    await propose(wrapper)
    expect(wrapper.text()).not.toContain('admin only')
    expect(wrapper.text()).toContain('appr-7')
  })

  it('does not call a list that could not be read a missing backup', async () => {
    getBackups.mockRejectedValueOnce(new HttpError(500, undefined, { detail: 'the store is away' }))
    const wrapper = await mountProposal()
    expect(wrapper.text()).toContain('the store is away')
    expect(wrapper.text()).not.toContain(texts.backupMissing)

    await wrapper.findAll('button').find((button) => button.text() === texts.retry)!.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="oauth-bundle-propose"]').exists()).toBe(true)
  })

  const offered = (wrapper: VueWrapper) =>
    wrapper.getComponent(BaseSelectMenu).props('options').map((option) => option.value)
  const inFuture = (seconds: number) => -seconds / 3600

  it('offers no backup whose time is further ahead than the server tolerates (#24267)', async () => {
    getBackups.mockResolvedValue([
      backup('far-ahead', inFuture(TOLERANCE_S + 60)),
      backup('a-little-ahead', inFuture(TOLERANCE_S - 60)),
    ])
    expect(offered(await mountProposal())).toEqual(['a-little-ahead'])
  })

  it('says why when every backup is ahead', async () => {
    getBackups.mockResolvedValue([backup('far-ahead', inFuture(TOLERANCE_S + 60))])
    const wrapper = await mountProposal()

    expect(wrapper.text()).toContain(texts.backupAhead)
    expect(wrapper.find('[data-testid="oauth-bundle-propose"]').exists()).toBe(false)
  })

  it("judges by the server's clock, not the browser's", async () => {
    getBackups.mockResolvedValue([backup('stamped-by-the-server', -1)])
    getSecretsBackupRules.mockImplementation(async () => rules(HOUR))
    expect(offered(await mountProposal())).toEqual(['stamped-by-the-server'])
  })

  describe('when time passes between the list and the proposal (#24267)', () => {
    beforeEach(() => vi.useFakeTimers({ toFake: ['Date'] }))
    afterEach(() => vi.useRealTimers())

    it('sends nothing for a backup that has grown too old, and chooses another', async () => {
      getBackups.mockResolvedValue([backup('backup-mid-00002', 20), backup('backup-new-00001', 1)])
      const wrapper = await mountProposal()
      vi.setSystemTime(Date.now() + 5 * HOUR)
      await propose(wrapper)

      expect(backendClient.post).not.toHaveBeenCalled()
      expect(wrapper.text()).toContain(texts.noLongerUsable)
      expect(offered(wrapper)).toEqual(['backup-new-00001'])
    })

    it('offers nothing once the only backup has grown too old', async () => {
      getBackups.mockResolvedValue([backup('backup-mid-00002', 20)])
      const wrapper = await mountProposal()
      vi.setSystemTime(Date.now() + 5 * HOUR)
      await propose(wrapper)

      expect(backendClient.post).not.toHaveBeenCalled()
      expect(wrapper.text()).toContain(texts.backupTooOld.replace('{hours}', '24'))
    })
  })

  it('offers nothing when what the server tolerates cannot be read', async () => {
    getSecretsBackupRules.mockRejectedValueOnce(new HttpError(500, undefined, { detail: 'no rules' }))
    const wrapper = await mountProposal()

    expect(wrapper.text()).toContain('no rules')
    expect(wrapper.find('[data-testid="oauth-bundle-propose"]').exists()).toBe(false)
  })
})
