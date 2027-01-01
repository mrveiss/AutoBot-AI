// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #14844: detaching a tool on the Roles page asks first when a workflow of the role needs it.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

import RoleToolsSection from '../RoleToolsSection.vue'

function serve(required_by: { role_id: string; workflow_id: string }[]): void {
  get.mockImplementation(async (url: string) => {
    if (url.endsWith('/usage')) return { role_ids: ['r1'], workflow_ids: ['wf'], required_by }
    if (url.endsWith('/shortfall')) return { rows: [] }
    return []
  })
}

async function detach() {
  const wrapper = mount(RoleToolsSection, {
    props: { companyId: 'c1', roleId: 'r1', tools: ['crm'], busy: false },
    global: { plugins: [i18n], stubs: { Teleport: true } },
  })
  await flushPromises()
  await wrapper.get('[aria-label="' + en.llcRoles.detach + ': crm"]').trigger('click')
  await flushPromises()
  return wrapper
}

describe('RoleToolsSection detach', () => {
  beforeEach(() => {
    get.mockReset()
  })

  it('lists the workflows that need the tool and detaches only after the answer', async () => {
    serve([{ role_id: 'r1', workflow_id: 'wf' }])
    const w = await detach()

    expect(w.get('[data-testid="tool-detach-needs"]').text()).toBe('wf')
    expect(w.emitted('detach')).toBeUndefined()

    await w.get('[data-testid="tool-detach-proceed"]').trigger('click')
    await flushPromises()
    expect(w.emitted('detach')).toEqual([['crm']])
  })

  it('detaches straight away when only another role needs it', async () => {
    serve([{ role_id: 'r2', workflow_id: 'wf' }])
    const w = await detach()

    expect(w.find('[data-testid="tool-detach-confirm"]').exists()).toBe(false)
    expect(w.emitted('detach')).toEqual([['crm']])
  })

  it('moves focus to the role heading once a confirmed detach is sent', async () => {
    const heading = document.createElement('h3')
    heading.tabIndex = -1
    heading.setAttribute('data-tools-anchor', '')
    document.body.appendChild(heading)
    serve([{ role_id: 'r1', workflow_id: 'wf' }])
    const w = await detach()

    await w.get('[data-testid="tool-detach-proceed"]').trigger('click')
    await flushPromises()

    expect(document.activeElement).toBe(heading)
    w.unmount()
    heading.remove()
  })
})
