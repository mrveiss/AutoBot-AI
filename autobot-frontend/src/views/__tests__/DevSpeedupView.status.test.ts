// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Author: mrveiss
/** The search index status section of the Dev Tools page (#20973). */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { HttpError } from '@autobot/ui'
import i18n from '@/i18n'

const get = vi.hoisted(() => vi.fn())
const post = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { get, post } }))
vi.mock('@/composables/analytics/useSourcesListEndpoint', () => ({
  useSourcesListEndpoint: () => ({
    sources: ref([{ id: 'src-1', name: 'My source' }]),
    loadSources: vi.fn(),
    loading: ref(false),
    error: ref(null),
  }),
}))

import DevSpeedupView from '@/views/DevSpeedupView.vue'

function answerWith(totalFiles: number, needsRebuild = false) {
  get.mockImplementation(async (url: string) =>
    url.includes('/dev-speedup/status')
      ? {
          status: 'operational',
          capabilities: { npu_acceleration: false },
          search_index: { total_files_indexed: totalFiles, languages: { python: totalFiles }, cache_keys: 0, needs_rebuild: needsRebuild },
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
    post.mockReset()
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

  it('says that an index in the older form has to be built again', async () => {
    answerWith(0, true)
    const wrapper = await mountAndCheck()

    expect(wrapper.text()).toContain('has to be built again')
    expect(wrapper.text()).not.toContain('No files are indexed for this source.')
    expect(wrapper.find('.index-build').text()).toBe('Build it again')
  })

  it('builds the index of the chosen source, then reads the status again', async () => {
    answerWith(0)
    const wrapper = await mountAndCheck()
    post.mockResolvedValue({ indexed_files: 3, skipped_files: 1, failed_files: 2 })
    answerWith(3)
    expect(wrapper.find('.index-build').text()).toBe('Build the index')

    await wrapper.find('.index-build').trigger('click')
    await flushPromises()

    expect(post).toHaveBeenCalledWith(
      expect.stringContaining('/code-search/index'),
      { root_path: '', source_id: 'src-1', force_reindex: true },
      expect.anything(),
    )
    expect(wrapper.text()).toContain('Files indexed: 3, skipped: 1, failed: 2.')
    expect(wrapper.find('.status-line').text()).toBe('Files indexed: 3')
  })

  it('offers no second build after a time limit until the status was read', async () => {
    answerWith(0)
    const wrapper = await mountAndCheck()
    post.mockRejectedValue(HttpError.withDetail(504, 'Gateway Timeout', 'timeout'))
    const statusReads = () => get.mock.calls.filter(([url]) => String(url).includes('/dev-speedup/status')).length

    await wrapper.find('.index-build').trigger('click')
    await flushPromises()

    expect(wrapper.find('.build-line').text()).toContain('may still be running')
    expect(wrapper.find('.index-build').exists()).toBe(false)
    expect(statusReads()).toBe(1)

    await wrapper.find('.status-check').trigger('click')
    await flushPromises()

    expect(wrapper.find('.index-build').exists()).toBe(true)
    expect(wrapper.find('.build-line').text()).toBe('')
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('does not call a build that indexed no file built', async () => {
    answerWith(0)
    const wrapper = await mountAndCheck()
    post.mockResolvedValue({ indexed_files: 0, skipped_files: 0, failed_files: 4 })

    await wrapper.find('.index-build').trigger('click')
    await flushPromises()

    expect(wrapper.find('.build-line').text()).toContain('no file could be indexed. Files that failed: 4')
    expect(wrapper.text()).not.toContain('Index built')
  })

  it('says that a build failed, without calling the server fault a reason', async () => {
    answerWith(0)
    const wrapper = await mountAndCheck()
    post.mockRejectedValue(new Error('boom'))

    await wrapper.find('.index-build').trigger('click')
    await flushPromises()

    expect(wrapper.find('.build-line').text()).toBe('The index build failed.')
  })
})
