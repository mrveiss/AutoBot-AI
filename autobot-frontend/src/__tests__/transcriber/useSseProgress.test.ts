// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { defineComponent, h } from 'vue'
import en from '@/i18n/locales/en.json'
import ProcessingProgress from '@/components/transcriber/ProcessingProgress.vue'
import { useSseProgress } from '@/composables/transcriber/useSseProgress'
import { fetchWithAuth } from '@/utils/fetchWithAuth'

vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))

const request = vi.mocked(fetchWithAuth)

/** A stream the test writes to and closes. */
function stream() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const body = new ReadableStream<Uint8Array>({ start: (c) => { controller = c } })
  return {
    response: new Response(body, { status: 200 }),
    send: (text: string) => controller.enqueue(new TextEncoder().encode(text)),
    close: () => controller.close(),
  }
}
const event = (data: unknown) => `data: ${JSON.stringify(data)}\n\n`

function follow() {
  const onChange = vi.fn()
  let progress!: ReturnType<typeof useSseProgress>
  const wrapper = mount(
    defineComponent({
      setup() {
        progress = useSseProgress(42, onChange)
        return () => h('div')
      },
    }),
  )
  progress.connect()
  return { wrapper, progress, onChange }
}

const signalOf = (call: number) => request.mock.calls[call][1]!.signal!

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  request.mockReset()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('useSseProgress', () => {
  it('reads the stream with the login, and is live once an event arrives', async () => {
    const source = stream()
    request.mockResolvedValue(source.response)
    const { progress, onChange } = follow()
    await flushPromises()
    expect(request.mock.calls[0][0]).toContain('/api/transcriber/recordings/42/progress')
    expect(progress.live.value).toBe(false)

    source.send(': keepalive\n\n' + event({ percent: 0, step: 'processing' }))
    await vi.waitFor(() => expect(progress.live.value).toBe(true))
    expect(progress.step.value).toBe('processing')
    expect(onChange).toHaveBeenCalledOnce()
  })

  it.each([{ percent: 100, step: 'complete' }, { error: true, step: 'abandoned' }])(
    'ends on %o and does not reconnect',
    async (last) => {
      const source = stream()
      request.mockResolvedValue(source.response)
      const { progress, onChange } = follow()
      source.send(event(last))
      await vi.waitFor(() => expect(onChange).toHaveBeenCalledOnce())
      await flushPromises()
      await vi.advanceTimersByTimeAsync(60000)

      expect(progress.live.value).toBe(false)
      expect(request).toHaveBeenCalledOnce()
    },
  )

  it('opens the stream again when it breaks off', async () => {
    const first = stream()
    request.mockResolvedValueOnce(first.response).mockRejectedValue(new Error('offline'))
    const { progress } = follow()
    first.send(event({ percent: 0, step: 'processing' }))
    await vi.waitFor(() => expect(progress.live.value).toBe(true))
    first.close()
    await vi.waitFor(() => expect(progress.live.value).toBe(false))

    await vi.advanceTimersByTimeAsync(2000)
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('does not ask again when it is refused', async () => {
    request.mockResolvedValue(new Response('', { status: 404 }))
    follow()
    await flushPromises()
    await vi.advanceTimersByTimeAsync(60000)

    expect(request).toHaveBeenCalledOnce()
  })

  it('closes the stream when the component goes', async () => {
    request.mockResolvedValue(stream().response)
    const { wrapper } = follow()
    await flushPromises()
    wrapper.unmount()

    expect(signalOf(0).aborted).toBe(true)
  })
})

describe('useSseProgress: a stream that goes quiet', () => {
  it('stays live while keepalives arrive, then gives the stream up and opens it again', async () => {
    const first = stream()
    request.mockResolvedValueOnce(first.response).mockResolvedValue(stream().response)
    const { progress, wrapper } = follow()
    first.send(event({ percent: 0, step: 'processing' }))
    await vi.waitFor(() => expect(progress.live.value).toBe(true))

    await vi.advanceTimersByTimeAsync(4000)
    first.send(': keepalive\n\n')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(4000)
    expect(progress.live.value).toBe(true)

    await vi.advanceTimersByTimeAsync(1000)
    expect(progress.live.value).toBe(false)
    expect(signalOf(0).aborted).toBe(true)

    await vi.advanceTimersByTimeAsync(2000)
    expect(request).toHaveBeenCalledTimes(2)
    wrapper.unmount()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('gives up a request that is never answered', async () => {
    request.mockReturnValue(new Promise<Response>(() => {}))
    const { wrapper } = follow()
    await vi.advanceTimersByTimeAsync(7000)

    expect(signalOf(0).aborted).toBe(true)
    expect(request).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })
})

describe('ProcessingProgress', () => {
  it('shows the state, reports changes and closes with the component', async () => {
    const source = stream()
    request.mockResolvedValue(source.response)
    const wrapper = mount(ProcessingProgress, {
      props: { recordingId: 7 },
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    })
    source.send(event({ percent: 0, step: 'pending' }))
    await vi.waitFor(() => expect(wrapper.emitted('changed')).toHaveLength(1))

    expect(wrapper.text()).toContain(en.transcriber.project.status.pending)
    expect(wrapper.emitted('live')).toEqual([[true]])
    wrapper.unmount()
    expect(signalOf(0).aborted).toBe(true)
  })
})
