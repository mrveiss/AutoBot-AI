// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #23103 AC2 -- HTTP-client level proof: loading the wizard's secret status
 * (real useWizardSecretStatus + real useSlmApi().listSecrets, mocked client)
 * issues `GET /secrets` and never a `/secrets/{key}/value` request.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'
import { jsonResponse } from './slmApiClient.testHelper'

const mockRaw = vi.fn()

vi.mock('@/utils/ApiClient', () => ({
  slmApiClient: { rawRequest: (...args: unknown[]) => mockRaw(...args) },
  default: { rawRequest: (...args: unknown[]) => mockRaw(...args) },
}))

import { useSlmApi } from './useSlmApi'
import { useWizardSecretStatus } from './useWizardSecretStatus'

type RawCall = [string, { method: string }]

describe('useWizardSecretStatus over the real HTTP seam (#23103)', () => {
  beforeEach(() => {
    mockRaw.mockReset()
    mockRaw.mockResolvedValue(jsonResponse([{ key: 'hf_token', category: 'api_key', description: '' }]))
  })

  it('listSecrets hits GET /secrets', async () => {
    await useSlmApi().listSecrets()

    const [url, opts] = mockRaw.mock.calls[0] as RawCall
    expect(url).toBe('/secrets')
    expect(opts.method).toBe('GET')
  })

  it('loading status makes no /secrets/{key}/value request', async () => {
    const { listSecrets } = useSlmApi()
    const { secretIsSet, loadSecretStatus } = useWizardSecretStatus(
      listSecrets, ['hf_token'], ref({ hf_token: '' }),
    )

    await loadSecretStatus()

    const urls = mockRaw.mock.calls.map(c => (c as RawCall)[0])
    expect(urls.length).toBeGreaterThan(0)
    expect(urls.filter(u => /\/secrets\/[^/]+\/value$/.test(u))).toEqual([])
    expect(secretIsSet.value.hf_token).toBe(true)
  })

  describe('step label and post-save refresh', () => {
    const setup = (initial: string) => {
      const values = ref<Record<string, string>>({ hf_token: initial })
      const status = useWizardSecretStatus(useSlmApi().listSecrets, ['hf_token'], values)
      return { values, ...status }
    }

    it('set token gives continue', async () => {
      const { loadSecretStatus, secretsStepLabelKey } = setup('')
      await loadSecretStatus()
      expect(secretsStepLabelKey.value).toBe('setupWizardView.continue')
    })

    it('unset token with empty field gives skipStep', async () => {
      mockRaw.mockResolvedValue(jsonResponse([]))
      const { loadSecretStatus, secretsStepLabelKey } = setup('')
      await loadSecretStatus()
      expect(secretsStepLabelKey.value).toBe('setupWizardView.skipStep')
    })

    it('unset token with input gives continue', async () => {
      mockRaw.mockResolvedValue(jsonResponse([]))
      const { loadSecretStatus, secretsStepLabelKey } = setup('hf_abc')
      await loadSecretStatus()
      expect(secretsStepLabelKey.value).toBe('setupWizardView.continue')
    })

    it('refreshAfterSave clears values and refreshes status', async () => {
      mockRaw.mockResolvedValue(jsonResponse([]))
      const { values, loadSecretStatus, refreshAfterSave, secretIsSet, hfPlaceholderKey, secretsStepLabelKey } =
        setup('hf_abc')
      await loadSecretStatus()
      expect(secretIsSet.value.hf_token).toBe(false)

      mockRaw.mockResolvedValue(jsonResponse([{ key: 'hf_token', category: 'api_key', description: '' }]))
      await refreshAfterSave()

      expect(values.value.hf_token).toBe('')
      expect(secretIsSet.value.hf_token).toBe(true)
      expect(hfPlaceholderKey.value).toBe('setupWizardView.keyAlreadySetPlaceholder')
      expect(secretsStepLabelKey.value).toBe('setupWizardView.continue')
    })

    it('refreshAfterSave marks a typed key set even when the status reload fails', async () => {
      mockRaw.mockResolvedValue(jsonResponse([]))
      const { values, loadSecretStatus, refreshAfterSave, secretIsSet, secretsStepLabelKey } = setup('hf_abc')
      await loadSecretStatus()
      expect(secretIsSet.value.hf_token).toBe(false)

      mockRaw.mockRejectedValue(new Error('network down'))
      await expect(refreshAfterSave()).resolves.toBeUndefined()

      expect(values.value.hf_token).toBe('')
      expect(secretIsSet.value.hf_token).toBe(true)
      expect(secretsStepLabelKey.value).toBe('setupWizardView.continue')
    })

    it('ignores a late response from an older request (#23103 review)', async () => {
      const present = jsonResponse([{ key: 'hf_token', category: 'api_key', description: '' }])
      let releaseOld: (r: unknown) => void = () => {}
      mockRaw.mockReturnValueOnce(new Promise(res => { releaseOld = res }))
      const { values, loadSecretStatus, refreshAfterSave, secretIsSet } = setup('hf_abc')
      const oldLoad = loadSecretStatus()

      mockRaw.mockResolvedValue(present)
      await refreshAfterSave()
      expect(values.value.hf_token).toBe('')
      expect(secretIsSet.value.hf_token).toBe(true)

      releaseOld(jsonResponse([]))
      await oldLoad
      expect(secretIsSet.value.hf_token).toBe(true)
    })

    it('failed load is distinct from empty and keeps confirmed status', async () => {
      const { loadSecretStatus, statusLoadFailed, secretIsSet, secretsStepLabelKey } = setup('')
      await loadSecretStatus()
      expect(statusLoadFailed.value).toBe(false)

      mockRaw.mockRejectedValue(new Error('network down'))
      await loadSecretStatus()
      expect(statusLoadFailed.value).toBe(true)
      expect(secretIsSet.value.hf_token).toBe(true)

      mockRaw.mockResolvedValue(jsonResponse([]))
      await loadSecretStatus()
      expect(statusLoadFailed.value).toBe(false)
      expect(secretIsSet.value.hf_token).toBe(false)
      expect(secretsStepLabelKey.value).toBe('setupWizardView.skipStep')
    })

    it('initial failed load reports unknown, not unset', async () => {
      mockRaw.mockRejectedValue(new Error('network down'))
      const { loadSecretStatus, statusLoadFailed, secretsStepLabelKey } = setup('')
      await loadSecretStatus()
      expect(statusLoadFailed.value).toBe(true)
      expect(secretsStepLabelKey.value).toBe('setupWizardView.continue')
    })

    it('refreshAfterSave keeps a value edited while the save was pending', async () => {
      const { values, snapshotValues, refreshAfterSave } = setup('token_a')
      snapshotValues()
      values.value.hf_token = 'token_b'
      await refreshAfterSave()
      expect(values.value.hf_token).toBe('token_b')
    })
  })
})
