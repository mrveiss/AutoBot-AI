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
import apiClient from '@/utils/ApiClient'

vi.mock('@/utils/ApiClient', () => ({ default: { callRaw: vi.fn() } }))

const request = vi.mocked(apiClient.callRaw)

/** A stream the test writes to and closes. */
function stream() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const cancel = vi.fn()
  const body = new ReadableStream<Uint8Array>({ start: (c) => { controller = c }, cancel })
  return {
    cancel,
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

const optionsOf = (call: number) =>
  (request.mock.calls[call] as unknown[])[2] as { path: { recording_id: number }; signal: AbortSignal; keepSessionOn401: boolean }
const signalOf = (call: number) => optionsOf(call).signal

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
    expect(request.mock.calls[0].slice(0, 2)).toEqual(['get', '/api/transcriber/recordings/{recording_id}/progress'])
    expect(optionsOf(0)).toMatchObject({ path: { recording_id: 42 }, keepSessionOn401: true })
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

  it('cancels the pending read when the component goes, and does not reconnect', async () => {
    const source = stream()
    request.mockResolvedValue(source.response)
    const { wrapper } = follow()
    await flushPromises()
    wrapper.unmount()
    await flushPromises()
    await vi.advanceTimersByTimeAsync(60000)

    expect(signalOf(0).aborted).toBe(true)
    expect(source.cancel).toHaveBeenCalledOnce()
    expect(request).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('cancels a stream whose answer arrives after it was given up, without reading it', async () => {
    const source = stream()
    let answer!: (response: Response) => void
    request.mockReturnValue(new Promise<Response>((resolve) => { answer = resolve }))
    const { progress, onChange } = follow()
    progress.disconnect()
    source.send(event({ percent: 0, step: 'processing' }))
    answer(source.response)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(60000)

    expect(source.cancel).toHaveBeenCalledOnce()
    expect(onChange).not.toHaveBeenCalled()
    expect(request).toHaveBeenCalledOnce()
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
    expect(first.cancel).toHaveBeenCalledOnce()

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
