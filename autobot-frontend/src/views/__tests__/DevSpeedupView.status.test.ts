// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Author: mrveiss
/** The search index status section of the Dev Tools page (#20973). */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import i18n from '@/i18n'

const get = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { get } }))
vi.mock('@/composables/analytics/useSourcesListEndpoint', () => ({
  useSourcesListEndpoint: () => ({
    sources: ref([{ id: 'src-1', name: 'My source' }]),
    loadSources: vi.fn(),
    loading: ref(false),
    error: ref(null),
  }),
}))

import DevSpeedupView from '@/views/DevSpeedupView.vue'

function answerWith(totalFiles: number) {
  get.mockImplementation(async (url: string) =>
    url.includes('/dev-speedup/status')
      ? {
          status: 'operational',
          capabilities: { npu_acceleration: false },
          search_index: { total_files_indexed: totalFiles, languages: { python: totalFiles }, cache_keys: 0 },
        }
      : { templates: [], actions: [] },
  )
}

async function mountAndCheck() {
  const wrapper = mount(DevSpeedupView, { global: { plugins: [i18n], stubs: { Icon: true } } })
  await flushPromises()
  const statusCalls = () => get.mock.calls.filter(([url]) => String(url).includes('/dev-speedup/status'))
  expect(statusCalls()).toHaveLength(0)
  expect(wrapper.text()).toContain('Not checked yet.')
  await wrapper.find('.index-status select').setValue('src-1')
  await wrapper.find('.status-check').trigger('click')
  await flushPromises()
  expect(statusCalls()).toHaveLength(1)
  return wrapper
}

describe('DevSpeedupView search index status', () => {
  beforeEach(() => {
    get.mockReset()
  })

  it('checks only when asked and shows what is indexed', async () => {
    answerWith(7)
    const wrapper = await mountAndCheck()

    expect(wrapper.text()).toContain('Files indexed: 7')
    expect(wrapper.text()).toContain('python: 7')
  })

  it('says that nothing is indexed, which is not a failure', async () => {
    answerWith(0)
    const wrapper = await mountAndCheck()

    expect(wrapper.text()).toContain('No files are indexed for this source.')
    expect(wrapper.text()).not.toContain('The status check failed')
  })
})
