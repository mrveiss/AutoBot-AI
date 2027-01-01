// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** A recording that loses its stream is polled again (#22861): the real ProcessingProgress, a fake server. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import en from '@/i18n/locales/en.json'
import ProjectDetailView from '@/views/transcriber/ProjectDetailView.vue'
import RerunDialog from '@/components/transcriber/RerunDialog.vue'
import UploadModal from '@/components/transcriber/UploadModal.vue'
import apiClient from '@/utils/ApiClient'

const api = { getProject: vi.fn(), listRecordings: vi.fn(), getRecording: vi.fn(), listProjectSpeakers: vi.fn() }
vi.mock('@/composables/transcriber/useTranscriberApi', () => ({ useTranscriberApi: () => api }))
vi.mock('vue-router', () => ({ useRoute: () => ({ params: { projectId: '1' } }), useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/utils/ApiClient', () => ({ default: { callRaw: vi.fn() } }))

const request = vi.mocked(apiClient.callRaw)
const recording = (id: number, status: string) => ({
  id, project_id: 1, filename: `rec-${id}.mp3`, duration: 65, status, uploaded_at: '2026-01-02T00:00:00Z',
  failure_stage: null, failure_reason: null,
})
// The streams that send an event and then keepalives, as the server does; any other stays silent.
let delivering = new Set<number>()
function serve(...args: unknown[]) {
  const id = (args[2] as { path: { recording_id: number } }).path.recording_id
  let beat: ReturnType<typeof setInterval>
  const body = new ReadableStream<Uint8Array>({
    start: (stream) => {
      if (!delivering.has(id)) return
      const send = (text: string) => stream.enqueue(new TextEncoder().encode(text))
      send('data: {"percent":0,"step":"processing"}\n\n')
      beat = setInterval(() => send(': keepalive\n\n'), 1000)
    },
    cancel: () => clearInterval(beat),
  })
  return Promise.resolve(new Response(body, { status: 200 }))
}

async function open(list: ReturnType<typeof recording>[]) {
  api.listRecordings.mockResolvedValue(list)
  const wrapper = mount(ProjectDetailView, {
    global: {
      plugins: [createPinia(), createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: { UploadModal: true, RerunDialog: true, ProjectSpeakers: true },
    },
  })
  await flushPromises()
  return wrapper
}

/** The recordings asked about during one poll interval. */
async function polledIds() {
  await flushPromises()
  api.getRecording.mockClear()
  await vi.advanceTimersByTimeAsync(4000)
  return [...new Set(api.getRecording.mock.calls.map(([id]) => id))].sort()
}

describe('ProjectDetailView: live and polled recordings', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
    setActivePinia(createPinia())
    delivering = new Set([1, 2, 3])
    api.getProject.mockResolvedValue({ id: 1, name: 'Interviews', description: '' })
    api.getRecording.mockImplementation(async (id: number) => recording(id, 'processing'))
    request.mockReset()
    request.mockImplementation(serve)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  const three = () => [1, 2, 3].map((id) => recording(id, 'processing'))

  it('polls none of three live streams, and the third once an upload takes its place', async () => {
    const wrapper = await open(three())
    expect(await polledIds()).toEqual([])

    wrapper.findComponent(UploadModal).vm.$emit('uploaded', recording(4, 'pending'))
    expect(await polledIds()).toEqual([3, 4])
    wrapper.unmount()
  })

  it('does the same when an earlier row is run again', async () => {
    const wrapper = await open([recording(9, 'complete'), ...three()])
    expect(await polledIds()).toEqual([])

    wrapper.findComponent(RerunDialog).vm.$emit('queued', recording(9, 'pending'))
    expect(await polledIds()).toEqual([3, 9])
    wrapper.unmount()
  })

  it('does not take the streams from before a reload as live', async () => {
    const wrapper = await open(three())
    expect(await polledIds()).toEqual([])

    delivering = new Set()
    api.listRecordings.mockResolvedValue(three())
    await (wrapper.vm as unknown as { load: () => Promise<void> }).load()
    expect(await polledIds()).toEqual([1, 2, 3])
    wrapper.unmount()
  })

  it('shows a known failure in the reader\'s words and never the server text', async () => {
    const wrapper = await open([
      { ...recording(5, 'error'), failure_stage: 'DiskReserveError', failure_reason: 'server words' },
      { ...recording(6, 'error'), failure_stage: 'ValueError', failure_reason: 'Traceback: boom' },
    ] as never)

    expect(wrapper.findAll('.recording-failure').map((line) => line.text())).toEqual([
      en.transcriber.failure.diskFull,
      en.transcriber.view.failed,
    ])
    wrapper.unmount()
  })

  it('wraps a long project name and its description', async () => {
    api.getProject.mockResolvedValue({ id: 1, name: 'N'.repeat(120), description: 'A long description' })
    const wrapper = await open([])

    expect(wrapper.find('.project-title').classes()).toContain('break-all')
    expect(wrapper.find('.project-description').text()).toBe('A long description')
    wrapper.unmount()
  })
})
