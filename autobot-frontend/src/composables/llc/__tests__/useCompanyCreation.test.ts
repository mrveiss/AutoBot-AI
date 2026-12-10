// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #22965: a failed company creation shows the backend error-envelope message, never raw JSON.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { ref } from 'vue'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const post = vi.fn()
const push = vi.fn()
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ post }) }))
vi.mock('@/composables/llc/useCompanyTemplates', () => ({ useCompanyTemplates: () => ({ importTemplate: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import { useCompanyCreation } from '../useCompanyCreation'

const config = ref({ name: 'Acme Corp', issue_prefix: 'ACME', mission: '', monthly_budget_cents: 10000, brand_color: '#667eea' })

async function failWith(err: unknown) {
  post.mockRejectedValue(err)
  const { error, createCompany } = useCompanyCreation(config, ref(null), ref({}))
  await createCompany()
  return error.value
}

describe('useCompanyCreation error text (#22965)', () => {
  beforeEach(() => { post.mockReset(); push.mockReset() })

  it('shows the envelope message of a wrapped detail, not its JSON', async () => {
    const detail = { error: { message: 'Slug already taken', code: 'CONFLICT' } }
    const text = await failWith(HttpError.withDetail(409, 'Conflict', detail))
    expect(text).toBe('Slug already taken')
    expect(text).not.toContain('{')
  })

  it('shows the translated fallback key for a detail it cannot read', async () => {
    const text = await failWith(HttpError.withDetail(400, 'Bad Request', { code: 'WIP' }))
    expect(text).toBe('llc.wizard.createFailed')
    expect(en.llc.wizard.createFailed).toBeTruthy()
  })

  it('says the details are too large for a body-size refusal, which carries no detail', async () => {
    const body = { error: 'PAYLOAD_TOO_LARGE', details: 'Request body exceeds the 1048576 byte limit.' }
    const text = await failWith(new HttpError(413, 'Payload Too Large', body))
    expect(text).toBe('llc.wizard.tooLarge')
    expect(en.llc.wizard.tooLarge).toBeTruthy()
  })

  it('shows a validation message with its field, not its JSON', async () => {
    const detail = [{ loc: ['body', 'name'], msg: 'field required' }]
    const text = await failWith(HttpError.withDetail(422, 'Unprocessable', detail))
    expect(text).toBe('name: field required')
  })

  it('navigates to the new company on success and leaves no error', async () => {
    post.mockResolvedValue({ id: 'c1' })
    const { error, createCompany } = useCompanyCreation(config, ref(null), ref({}))
    await createCompany()
    expect(error.value).toBeNull()
    expect(push).toHaveBeenCalledWith({ path: '/llc/companies/c1', query: { welcome: 'plan' } })
  })
})
