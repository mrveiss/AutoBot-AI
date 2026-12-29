// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** The code source window shows the server's own reason when an assignment is refused (#23988). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'

const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('@/composables/useSlmApi', () => ({
  useSlmApi: () => ({ getNodes: vi.fn().mockResolvedValue([]) }),
}))
vi.mock('@/utils/ApiClient', () => ({ default: { post } }))

import CodeSourceModal from './CodeSourceModal.vue'

async function assign(error: unknown): Promise<string> {
  post.mockRejectedValue(error)
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const wrapper = mount(CodeSourceModal, {
    props: { currentNodeId: 'node-1' },
    global: { plugins: [createPinia(), i18n], stubs: { teleport: true } },
  })
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === en.codeSourceModal.update)!.trigger('click')
  await flushPromises()
  return wrapper.text()
}

describe('CodeSourceModal refusals', () => {
  beforeEach(() => {
    post.mockReset()
  })

  it('shows the reason the server gave, without the status line', async () => {
    const text = await assign(new HttpError(404, 'Not Found', { detail: 'This node is not in the fleet' }))
    expect(text).toContain('This node is not in the fleet')
    expect(text).not.toContain('HTTP 404')
  })

  it('shows its own text when the server gave no reason', async () => {
    expect(await assign(new HttpError(500, 'Internal Server Error'))).toContain(en.codeSourceModal.failedToAssign)
  })

  it('says the change may still be going through when no answer came', async () => {
    expect(await assign(new TypeError('Failed to fetch'))).toContain(en.codeSourceModal.assignUnanswered)
  })
})
