// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// What a user typed or corrected survives late answers, refusals and filters.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import en from '@/i18n/locales/en.json'
import SegmentTable from '@/components/transcriber/SegmentTable.vue'
import SpeakersPanel from '@/components/transcriber/SpeakersPanel.vue'
import WaveformPlayer from '@/components/transcriber/WaveformPlayer.vue'
import TranscriptView from '@/views/transcriber/TranscriptView.vue'

const api = {
  updateSegment: vi.fn(),
  updateSpeaker: vi.fn(),
  listProjectSpeakers: vi.fn(),
  getRecording: vi.fn(),
  getTranscript: vi.fn(),
  getWaveform: vi.fn(),
  setSegmentSpeaker: vi.fn(),
  issueMediaTicket: vi.fn(),
  mediaUrl: (id: number) => `/media/${id}`,
}
vi.mock('@/composables/transcriber/useTranscriberApi', () => ({ useTranscriberApi: () => api }))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { recordingId: '7' } }),
  onBeforeRouteLeave: () => undefined,
}))

const handlers: Record<string, (value?: unknown) => void> = {}
vi.mock('wavesurfer.js', () => ({
  default: {
    create: () => ({
      on: (name: string, handler: (value?: unknown) => void) => { handlers[name] = handler },
      load: () => new Promise(() => undefined),
      destroy: () => undefined,
    }),
  },
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const segment = (id: number, speaker_id: number, text: string) => ({
  id, recording_id: 7, speaker_id, start_time: id, end_time: id + 1, text, original_text: text,
  is_edited: false, is_overlap: false,
})
const speaker = (id: number, display_name: string) => ({
  id, recording_id: 7, label: `S${id}`, display_name, language: null, project_speaker_id: null,
})
const SEGMENTS = [segment(1, 1, 'one'), segment(2, 2, 'two'), segment(3, 1, 'three')]
const SPEAKERS = [speaker(1, 'Ada'), speaker(2, 'Ben')]

beforeEach(() => {
  setActivePinia(createPinia())
  api.listProjectSpeakers.mockResolvedValue([])
})

describe('SegmentTable', () => {
  const table = (segments = SEGMENTS) =>
    mount(SegmentTable, {
      props: { segments: segments as never, speakers: SPEAKERS as never, order: [1, 2, 3] },
      global: { plugins: [i18n] },
      attachTo: document.body,
    })

  it('keeps the typed text and says so when a save is refused', async () => {
    api.updateSegment.mockRejectedValue(new Error('409'))
    const wrapper = table()
    await wrapper.find('.segment-text').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    const box = wrapper.find<HTMLTextAreaElement>('.segment-edit-input')
    expect(document.activeElement).toBe(box.element)
    await box.setValue('one corrected')
    await box.trigger('keydown', { key: 'Enter' })
    await flushPromises()

    expect(wrapper.find<HTMLTextAreaElement>('.segment-edit-input').element.value).toBe('one corrected')
    expect(wrapper.text()).toContain(en.transcriber.correct.notSaved)
    wrapper.unmount()
  })

  it('opens the editor for Space and for a click without a pointer, not for one mouse click', async () => {
    const wrapper = table()
    const text = () => wrapper.find('[data-segment-text="1"]')
    await text().trigger('click', { detail: 1 })
    expect(wrapper.find('.segment-edit-input').exists()).toBe(false)
    await text().trigger('click', { detail: 0 })
    const box = wrapper.find('.segment-edit-input')
    expect(box.attributes('aria-label')).toBe(en.transcriber.correct.text)
    await box.trigger('keydown', { key: 'Escape' })
    await flushPromises()
    await text().trigger('keydown', { key: ' ' })
    expect(wrapper.find('.segment-edit-input').exists()).toBe(true)
    wrapper.unmount()
  })

  it('offers no join across a segment the filter hides', () => {
    const all = table()
    expect(all.findAll('.segment-join')).toHaveLength(2)
    all.unmount()
    const filtered = table([SEGMENTS[0], SEGMENTS[2]])
    expect(filtered.findAll('.segment-join')).toHaveLength(0)
    filtered.unmount()
  })
})

describe('SpeakersPanel', () => {
  it('does not reset a name being typed when another one has been saved', async () => {
    api.updateSpeaker.mockResolvedValue({})
    const wrapper = mount(SpeakersPanel, {
      props: { projectId: 1, speakers: SPEAKERS as never },
      global: { plugins: [i18n] },
    })
    const [first, second] = wrapper.findAll<HTMLInputElement>('input')
    await first.setValue('Ada New')
    // Typed, not committed: setValue would also send the change event.
    second.element.value = 'Benj'
    await second.trigger('input')
    await flushPromises()
    await wrapper.setProps({ speakers: [speaker(1, 'Ada New'), speaker(2, 'Ben')] as never })

    expect(second.element.value).toBe('Benj')
    expect(first.element.value).toBe('Ada New')
  })
})

describe('WaveformPlayer', () => {
  it('reports one failure for media that is refused while load never settles', async () => {
    const wrapper = mount(WaveformPlayer, {
      props: { audioUrl: '/media/7', peaks: [0.1] },
      global: { plugins: [i18n] },
    })
    await vi.waitFor(() => expect(handlers.error).toBeDefined())
    handlers.error(new Error('403'))
    handlers.error(new Error('403'))
    expect(wrapper.emitted('failed')).toHaveLength(1)
  })
})

describe('TranscriptView', () => {
  it('ignores an older answer that arrives after a newer one', async () => {
    const recording = { id: 7, project_id: 1, filename: 'a.mp3', status: 'complete' }
    const answer = (text: string) => ({ recording, speakers: SPEAKERS, segments: [segment(1, 1, text)] })
    api.getRecording.mockResolvedValue(recording)
    api.getWaveform.mockResolvedValue({ peaks: [] })
    api.issueMediaTicket.mockRejectedValue(new Error('no player in this test'))
    api.setSegmentSpeaker.mockResolvedValue({})
    api.getTranscript.mockResolvedValueOnce(answer('first'))
    const names = ['TranscriptVersions', 'SpeakersPanel', 'SpeakerSuggestions', 'RecordingNotices']
    const wrapper = mount(TranscriptView, {
      global: { plugins: [i18n], stubs: Object.fromEntries(names.map((name) => [name, true])) },
    })
    await flushPromises()

    let answerOlder!: (value: unknown) => void
    api.getTranscript
      .mockReturnValueOnce(new Promise((resolve) => { answerOlder = resolve }))
      .mockResolvedValueOnce(answer('newest'))
    const rows = wrapper.findComponent(SegmentTable)
    rows.vm.$emit('reassign', 1, 2)
    await flushPromises()
    rows.vm.$emit('reassign', 1, 1)
    await flushPromises()
    answerOlder(answer('stale'))
    await flushPromises()

    expect(wrapper.find('.segment-text').text()).toBe('newest')
    wrapper.unmount()
  })
})
