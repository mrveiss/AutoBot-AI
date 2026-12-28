// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Tests for EmbeddingSwitchManager.vue (#22461): status rendering for every switch state, start behind a
 * confirm dialog, cancel while a switch is active, backend refusals shown verbatim, and the contract that
 * the view calls the real /api/embeddings routes.
 *
 * vitest.config has mockReset: true, so every mock implementation is re-applied in beforeEach.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  call: vi.fn(),
  callRaw: vi.fn(),
  confirm: vi.fn(),
  poller: vi.fn(),
}))

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/utils/ApiClient', () => ({ default: { call: mocks.call, callRaw: mocks.callRaw } }))
vi.mock('@/composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({ confirm: mocks.confirm }),
}))
vi.mock('@/composables/useBackoffPoller', () => ({ useBackoffPoller: mocks.poller }))
// The real module pulls in @/i18n (createI18n), which the vue-i18n mock above does not provide.
// The #23023 contract: an HttpError shows its backend detail or the fallback, never its `HTTP <status>` log text.
vi.mock('@/utils/errorExtract', async () => {
  const { httpErrorText } = await import('@autobot/ui')
  return { extractApiErrorMessage: (err: unknown, fallback: string) => httpErrorText(err, fallback) }
})

import { HttpError } from '@autobot/ui'
import EmbeddingSwitchManager from '../EmbeddingSwitchManager.vue'
import { BaseSelectMenu } from '@autobot/ui'

const MODELS = {
  active: 'model-a',
  models: [
    { name: 'model-a', available: true, active: true },
    { name: 'model-b', available: true, active: false },
  ],
}

function status(state: string, extra: Record<string, unknown> = {}) {
  return { data: { state, done: 0, total: 0, failed: 0, lock_unknown: false, ...extra } }
}

function route(switchStatus: unknown) {
  mocks.call.mockImplementation(async (method: string, path: string) => {
    if (path === '/api/embeddings/models') return { data: MODELS }
    if (path === '/api/embeddings/switch/status') return switchStatus
    return switchStatus
  })
  mocks.callRaw.mockResolvedValue({ ok: true, json: async () => switchStatus })
}

async function mountView(switchStatus: unknown) {
  route(switchStatus)
  const wrapper = mount(EmbeddingSwitchManager, {
    global: {
      mocks: {
        $t: (key: string, params?: Record<string, unknown>) =>
          `${key}${params ? JSON.stringify(params) : ''}`,
      },
    },
  })
  await flushPromises()
  return wrapper
}

const buttonByKey = (wrapper: ReturnType<typeof mount>, key: string) =>
  wrapper.findAll('button').find((b) => b.text().includes(key))

describe('EmbeddingSwitchManager', () => {
  beforeEach(() => {
    mocks.call.mockReset()
    mocks.callRaw.mockReset()
    mocks.confirm.mockReset()
    mocks.poller.mockReset()
    mocks.poller.mockReturnValue({ start: vi.fn(), stop: vi.fn() })
  })

  it('loads status and models from the real routes', async () => {
    await mountView(status('idle'))
    expect(mocks.call).toHaveBeenCalledWith('get', '/api/embeddings/switch/status')
    expect(mocks.call).toHaveBeenCalledWith('get', '/api/embeddings/models')
  })

  it.each([
    'idle',
    'building',
    'settling',
    'completed',
    'completed_with_warnings',
    'failed',
    'cancelled',
    'stale',
    'orphaned',
  ])('renders the %s state', async (state) => {
    const wrapper = await mountView(status(state))
    expect(wrapper.get('[data-testid="switch-status"]').text()).toContain(
      `knowledge.embeddingSwitch.states.${state}`,
    )
  })

  it('shows current model, target model and progress while building', async () => {
    const wrapper = await mountView(
      status('building', { model: 'model-b', done: 25, total: 100, failed: 1 }),
    )
    const text = wrapper.get('[data-testid="switch-status"]').text()
    expect(text).toContain('"model":"model-a"')
    expect(text).toContain('"model":"model-b"')
    expect(text).toContain('"done":25,"total":100,"failed":1')
  })

  it('explains an orphaned claim and names the TTL setting', async () => {
    const wrapper = await mountView(status('orphaned'))
    expect(wrapper.get('[data-testid="orphaned-hint"]').text()).toContain(
      'AUTOBOT_EMBEDDING_SWITCH_STALE_SECONDS',
    )
  })

  it('warns when the claim registry could not be read', async () => {
    const wrapper = await mountView(status('building', { lock_unknown: true }))
    expect(wrapper.find('[data-testid="switch-lock-unknown"]').exists()).toBe(true)
  })

  it('offers only models other than the active one', async () => {
    const wrapper = await mountView(status('idle'))
    const options = wrapper.getComponent(BaseSelectMenu).props('options')
    expect(options.map((o: { value: string }) => o.value)).toEqual(['model-b'])
  })

  it('does not start when the confirm dialog is declined', async () => {
    const wrapper = await mountView(status('idle'))
    wrapper.getComponent(BaseSelectMenu).vm.$emit('update:modelValue', 'model-b')
    await flushPromises()
    mocks.confirm.mockResolvedValue(false)
    await buttonByKey(wrapper, 'knowledge.embeddingSwitch.start')!.trigger('click')
    await flushPromises()
    expect(mocks.confirm).toHaveBeenCalledTimes(1)
    expect(mocks.callRaw).not.toHaveBeenCalled()
  })

  it('starts the chosen model once confirmed', async () => {
    const wrapper = await mountView(status('idle'))
    wrapper.getComponent(BaseSelectMenu).vm.$emit('update:modelValue', 'model-b')
    await flushPromises()
    mocks.confirm.mockResolvedValue(true)
    await buttonByKey(wrapper, 'knowledge.embeddingSwitch.start')!.trigger('click')
    await flushPromises()
    expect(mocks.callRaw).toHaveBeenCalledWith('post', '/api/embeddings/switch', {
      body: { model: 'model-b' },
    })
  })

  it('shows a backend refusal verbatim', async () => {
    const wrapper = await mountView(status('idle'))
    wrapper.getComponent(BaseSelectMenu).vm.$emit('update:modelValue', 'model-b')
    await flushPromises()
    mocks.confirm.mockResolvedValue(true)
    mocks.callRaw.mockRejectedValueOnce(new Error('an embedding-model switch is already running'))
    await buttonByKey(wrapper, 'knowledge.embeddingSwitch.start')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="switch-error"]').text()).toContain(
      'an embedding-model switch is already running',
    )
  })

  it('shows the translated fallback, never blank or HTTP log text, for a refusal without a detail (#23023)', async () => {
    const wrapper = await mountView(status('idle'))
    wrapper.getComponent(BaseSelectMenu).vm.$emit('update:modelValue', 'model-b')
    await flushPromises()
    mocks.confirm.mockResolvedValue(true)
    mocks.callRaw.mockRejectedValueOnce(new HttpError(500, 'Internal Server Error'))
    await buttonByKey(wrapper, 'knowledge.embeddingSwitch.start')!.trigger('click')
    await flushPromises()
    const shown = wrapper.get('[data-testid="switch-error"]').text()
    expect(shown).toContain('knowledge.embeddingSwitch.actionFailed')
    expect(shown).not.toContain('HTTP 500')
  })

  it('hides cancel when idle and cancels while a switch is active', async () => {
    const idle = await mountView(status('idle'))
    expect(buttonByKey(idle, 'knowledge.embeddingSwitch.cancel')).toBeUndefined()
    const wrapper = await mountView(status('building'))
    await buttonByKey(wrapper, 'knowledge.embeddingSwitch.cancel')!.trigger('click')
    await flushPromises()
    expect(mocks.call).toHaveBeenCalledWith('delete', '/api/embeddings/switch')
  })

  it('shows a status-poll failure and clears it on the next successful poll', async () => {
    const wrapper = await mountView(status('building'))
    const poll = mocks.poller.mock.calls[0][0].fn as () => Promise<void>
    mocks.call.mockRejectedValueOnce(new Error('network down'))
    await expect(poll()).rejects.toThrow('network down')
    await flushPromises()
    expect(wrapper.get('[data-testid="switch-poll-error"]').text()).toContain(
      'knowledge.embeddingSwitch.pollFailed',
    )
    await poll()
    await flushPromises()
    expect(wrapper.find('[data-testid="switch-poll-error"]').exists()).toBe(false)
  })

  it('drops the poll warning when a cancel takes the switch terminal', async () => {
    const wrapper = await mountView(status('building'))
    const poll = mocks.poller.mock.calls[0][0].fn as () => Promise<void>
    mocks.call.mockRejectedValueOnce(new Error('network down'))
    await expect(poll()).rejects.toThrow('network down')
    await flushPromises()
    expect(wrapper.find('[data-testid="switch-poll-error"]').exists()).toBe(true)
    route(status('cancelled'))
    await buttonByKey(wrapper, 'knowledge.embeddingSwitch.cancel')!.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="switch-poll-error"]').exists()).toBe(false)
  })

  it('drops a status GET still pending when the cancel resolves', async () => {
    const wrapper = await mountView(status('building'))
    const poll = mocks.poller.mock.calls[0][0].fn as () => Promise<void>
    let release!: (v: unknown) => void
    mocks.call.mockImplementationOnce(() => new Promise((resolve) => (release = resolve)))
    const pending = poll()
    mocks.call.mockResolvedValueOnce(status('cancelled'))
    await buttonByKey(wrapper, 'knowledge.embeddingSwitch.cancel')!.trigger('click')
    await flushPromises()
    release(status('building'))
    await pending
    await flushPromises()
    expect(wrapper.get('[data-testid="switch-status"]').text()).toContain(
      'knowledge.embeddingSwitch.states.cancelled',
    )
  })

  it('refetches the model list when the switch reaches a successful terminal state', async () => {
    await mountView(status('building'))
    const poll = mocks.poller.mock.calls[0][0].fn as () => Promise<void>
    const modelCalls = () =>
      mocks.call.mock.calls.filter(([, path]) => path === '/api/embeddings/models').length
    expect(modelCalls()).toBe(1)
    route(status('completed'))
    await poll()
    await flushPromises()
    expect(modelCalls()).toBe(2)
  })
})
