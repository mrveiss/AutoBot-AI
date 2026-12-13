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
})
