// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #14844: a process's required tools: not declared, none and a list stay apart; a refused save keeps the choice.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseSegmented } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const patch = vi.fn()
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, patch }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

import ProcessRequiredTools from '../handbook/ProcessRequiredTools.vue'

const SCOPE = { headers: { 'X-Organization-Id': 'c1' } }

function serve(required_tools: string[] | null, canManage = true): void {
  get.mockImplementation(async (url: string) => {
    if (url.endsWith('/members')) {
      const standing = { viewer_can_manage: canManage, viewer_is_company_admin: canManage }
      return { members: [], viewer_grantable_roles: [], ...standing }
    }
    if (url.includes('/processes/')) return { process_key: 'p1', required_tools }
    return [{ name: 'crm' }, { name: 'mail' }]
  })
}

async function mountInput() {
  const props = { companyId: 'c1', processKey: 'p1' }
  const wrapper = mount(ProcessRequiredTools, { props, global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}
type Wrapper = Awaited<ReturnType<typeof mountInput>>
const pick = (w: Wrapper, mode: string) => w.findComponent(BaseSegmented).vm.$emit('update:modelValue', mode)
const save = async (w: Wrapper) => {
  await w.get('[data-testid="required-tools-form"]').trigger('submit')
  await flushPromises()
}

describe('ProcessRequiredTools', () => {
  beforeEach(() => {
    get.mockReset()
    patch.mockReset()
  })

  it('chooses from the registered tools and saves the list for the shown company', async () => {
    serve(null)
    patch.mockResolvedValue({ required_tools: ['crm'] })
    const w = await mountInput()
    expect(w.get('[data-testid="required-tools-current"]').text()).toBe(en.llc.toolScreens.declare.undeclared)

    pick(w, 'list')
    await flushPromises()
    await w.get('[data-testid="required-tool-crm"] input').setValue(true)
    await save(w)

    expect(patch).toHaveBeenCalledWith('/api/llc/company-os/processes/p1', { required_tools: ['crm'] }, SCOPE)
    expect(w.get('[data-testid="required-tools-current"]').text()).toBe('crm')
  })

  it('sends [] for "needs no tools", not null', async () => {
    serve(null)
    patch.mockResolvedValue({ required_tools: [] })
    const w = await mountInput()

    pick(w, 'none')
    await flushPromises()
    await save(w)

    expect(patch).toHaveBeenCalledWith('/api/llc/company-os/processes/p1', { required_tools: [] }, SCOPE)
  })

  it('keeps the choice and shows why when the save is refused', async () => {
    serve(['crm'])
    patch.mockRejectedValue(new Error('HTTP 403: not an admin'))
    const w = await mountInput()

    await w.get('[data-testid="required-tool-mail"] input').setValue(true)
    await save(w)

    expect((w.get('[data-testid="required-tool-mail"] input').element as HTMLInputElement).checked).toBe(true)
    expect(w.get('[data-testid="required-tools-error"]').text()).toContain('not an admin')
  })

  it('offers no form to a member', async () => {
    serve(['crm'], false)
    const w = await mountInput()

    expect(w.get('[data-testid="required-tools-current"]').text()).toBe('crm')
    expect(w.find('[data-testid="required-tools-form"]').exists()).toBe(false)
  })
})
