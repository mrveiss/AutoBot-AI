// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { h } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { createPinia, setActivePinia } from 'pinia'
import ProjectDetailView from '@/views/transcriber/ProjectDetailView.vue'

// --- API mock ---------------------------------------------------------------
const getProject = vi.fn()
const listRecordings = vi.fn()
const getRecording = vi.fn()
const deleteRecording = vi.fn()
const cancelQueuedRun = vi.fn()

vi.mock('@/composables/transcriber/useTranscriberApi', () => ({
  useTranscriberApi: () => ({ getProject, listRecordings, getRecording, deleteRecording, cancelQueuedRun }),
}))

// --- router mock ------------------------------------------------------------
const push = vi.fn()
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { projectId: '1' } }),
  useRouter: () => ({ push }),
}))

// Stub child components — ProcessingProgress opens the progress stream,
// UploadModal teleports; we only assert wiring here.
const UploadModalStub = {
  name: 'UploadModal',
  props: ['projectId', 'open'],
  emits: ['close', 'uploaded'],
  setup() {
    return () => h('div', { class: 'upload-modal-stub' })
  },
}
const ProcessingProgressStub = {
  name: 'ProcessingProgress',
  props: ['recordingId'],
  emits: ['changed', 'live'],
  setup() {
    return () => h('div', { class: 'processing-progress-stub' })
  },
}

function recording(id: number, status: string, extra: Record<string, unknown> = {}) {
  return {
    id,
    project_id: 1,
    filename: `rec-${id}.mp3`,
    duration: 65,
    status,
    speaker_count: 0,
    process_seconds: null,
    engine_used: null,
    language_detected: null,
    uploaded_at: '2026-01-02T00:00:00Z',
    failure_stage: null,
    failure_reason: null,
    ...extra,
  }
}

function mountView() {
  return mount(ProjectDetailView, {
    global: {
      plugins: [createPinia(), createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: { UploadModal: UploadModalStub, ProcessingProgress: ProcessingProgressStub },
    },
  })
}

describe('ProjectDetailView.vue', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    getProject.mockResolvedValue({ id: 1, name: 'Interviews', description: 'Q3', created_at: '', user_id: 'u1' })
    listRecordings.mockResolvedValue([recording(10, 'complete'), recording(11, 'processing')])
    getRecording.mockResolvedValue(recording(11, 'complete'))
    deleteRecording.mockResolvedValue(undefined)
    push.mockClear()
  })

  it('loads the project and its recordings', async () => {
    const wrapper = mountView()
    await flushPromises()

    expect(getProject).toHaveBeenCalledWith(1)
    expect(listRecordings).toHaveBeenCalledWith(1)
    expect(wrapper.text()).toContain('Interviews')
    expect(wrapper.findAll('.recording-card')).toHaveLength(2)
  })

  it('follows each running recording by its progress stream', async () => {
    const wrapper = mountView()
    await flushPromises()

    const streams = wrapper.findAllComponents(ProcessingProgressStub)
    expect(streams.map((stream) => stream.props('recordingId'))).toEqual([11])
    streams[0].vm.$emit('changed')
    await flushPromises()

    expect(getRecording).toHaveBeenCalledExactlyOnceWith(11)
    expect(wrapper.findAllComponents(ProcessingProgressStub)).toHaveLength(0)
  })

  it('opens no more than three streams', async () => {
    listRecordings.mockResolvedValue([1, 2, 3, 4, 5].map((id) => recording(id, 'processing')))
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.findAllComponents(ProcessingProgressStub)).toHaveLength(3)
  })

  it('formats duration as m:ss', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('1:05')
  })

  it('navigates to the transcript for a complete recording', async () => {
    const wrapper = mountView()
    await flushPromises()

    // The first card (recording 10, complete) has an enabled "View transcript".
    const viewBtn = wrapper.findAll('.recording-card')[0].find('.recording-actions .view-transcript')
    expect(viewBtn.attributes('disabled')).toBeUndefined()
    await viewBtn.trigger('click')

    expect(push).toHaveBeenCalledWith({
      name: 'transcriber-transcript',
      params: { projectId: '1', recordingId: '10' },
    })
  })

  it('disables "View transcript" while a recording is still processing', async () => {
    const wrapper = mountView()
    await flushPromises()

    const processingBtn = wrapper.findAll('.recording-card')[1].find('.recording-actions .view-transcript')
    expect(processingBtn.attributes('disabled')).toBeDefined()
  })

  it('cancels a queued run, and only a queued one', async () => {
    listRecordings.mockResolvedValue([recording(10, 'complete'), recording(12, 'pending')])
    cancelQueuedRun.mockResolvedValue(recording(12, 'error', { failure_stage: 'Cancelled' }))
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.findAll('.cancel-queued-button')).toHaveLength(1)
    await wrapper.find('.cancel-queued-button').trigger('click')
    await flushPromises()

    expect(cancelQueuedRun).toHaveBeenCalledWith(12)
    expect(wrapper.find('.cancel-queued-button').exists()).toBe(false)
    expect(wrapper.text()).toContain(en.transcriber.rerun.cancelled)
  })

  it('prepends an uploaded recording to the list', async () => {
    const wrapper = mountView()
    await flushPromises()

    await wrapper.findComponent(UploadModalStub).vm.$emit('uploaded', recording(99, 'pending'))
    await flushPromises()

    const cards = wrapper.findAll('.recording-card')
    expect(cards).toHaveLength(3)
    expect(cards[0].text()).toContain('rec-99.mp3')
  })

  describe('polling while no stream delivers', () => {
    beforeEach(() => {
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    })
    afterEach(() => {
      vi.useRealTimers()
    })

    it('polls a processing recording, then stops once it settles', async () => {
      const wrapper = mountView()
      await flushPromises()
      expect(getRecording).not.toHaveBeenCalled()

      await vi.advanceTimersByTimeAsync(4000)
      await flushPromises()
      expect(getRecording).toHaveBeenCalledTimes(1)
      expect(getRecording).toHaveBeenCalledWith(11)

      // The refreshed row is "complete", so nothing is in progress: no further polls.
      await vi.advanceTimersByTimeAsync(12000)
      expect(getRecording).toHaveBeenCalledTimes(1)
      wrapper.unmount()
    })

    it('leaves a recording to its stream while events arrive', async () => {
      const wrapper = mountView()
      await flushPromises()
      wrapper.findComponent(ProcessingProgressStub).vm.$emit('live', true)
      await flushPromises()

      await vi.advanceTimersByTimeAsync(12000)
      expect(getRecording).not.toHaveBeenCalled()
      wrapper.unmount()
    })

    it('stops polling on unmount', async () => {
      const wrapper = mountView()
      await flushPromises()
      wrapper.unmount()

      await vi.advanceTimersByTimeAsync(12000)
      expect(getRecording).not.toHaveBeenCalled()
    })
  })
})
