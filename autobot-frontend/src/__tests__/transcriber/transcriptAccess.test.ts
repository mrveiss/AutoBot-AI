// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The transcript page works by keyboard and on a narrow screen, with the player kept in reach (#23668). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import { h, ref } from 'vue'
import en from '@/i18n/locales/en.json'
import WaveformPlayer from '@/components/transcriber/WaveformPlayer.vue'
import SegmentTable from '@/components/transcriber/SegmentTable.vue'
import TranscriptView from '@/views/transcriber/TranscriptView.vue'

const api = {
  getRecording: vi.fn(),
  getTranscript: vi.fn(),
  getWaveform: vi.fn(),
  issueMediaTicket: vi.fn(),
  mediaUrl: vi.fn(),
  kbStatus: vi.fn(),
}
vi.mock('@/composables/transcriber/useTranscriberApi', () => ({ useTranscriberApi: () => api }))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { recordingId: '7' } }),
  onBeforeRouteLeave: () => undefined,
}))

const seekTo = vi.fn()
const togglePlay = vi.fn()
vi.mock('@/composables/transcriber/useWaveform', () => ({
  useWaveform: () => ({
    currentTime: ref(65),
    duration: ref(120),
    isPlaying: ref(false),
    init: async () => undefined,
    seekTo,
    togglePlay,
  }),
}))

const i18n = () => createI18n({ legacy: false, locale: 'en', messages: { en } })
const RouterLink = { name: 'RouterLink', props: ['to'], template: '<a><slot /></a>' }

beforeEach(() => {
  setActivePinia(createPinia())
  seekTo.mockClear()
  togglePlay.mockClear()
})

describe('the audio player by keyboard', () => {
  const player = () => mount(WaveformPlayer, { props: { audioUrl: '/media/7' }, global: { plugins: [i18n()] } })

  it('plays and skips with named buttons', async () => {
    const wrapper = player()
    await wrapper.get('.waveform-play').trigger('click')
    await wrapper.get('.waveform-back').trigger('click')
    await wrapper.get('.waveform-forward').trigger('click')

    expect(togglePlay).toHaveBeenCalledOnce()
    expect(seekTo.mock.calls).toEqual([[55], [75]])
    expect(wrapper.get('.waveform-back').attributes('aria-label')).toBe(en.transcriber.player.back)
  })

  it('seeks with a slider that reads the time out', async () => {
    const slider = player().get('input[type="range"]')
    expect(slider.attributes('aria-label')).toBe(en.transcriber.player.position)
    expect(slider.attributes('aria-valuetext')).toBe('1:05 / 2:00')
    await slider.setValue('90')
    expect(seekTo).toHaveBeenCalledWith(90)
  })
})

describe('the transcript page on a narrow screen', () => {
  const recording = { id: 7, project_id: 1, filename: 'a.mp4', status: 'complete', has_transcript: true, has_video: true }
  const segments = [
    { id: 1, recording_id: 7, speaker_id: 1, start_time: 0, end_time: 5, text: 'Hello', original_text: 'Hello', is_edited: false, is_overlap: false },
  ]

  it('keeps the video in a dock that stays while the transcript scrolls, and stacks each row', async () => {
    api.getRecording.mockResolvedValue(recording)
    api.getTranscript.mockResolvedValue({ recording, speakers: [], segments })
    api.getWaveform.mockResolvedValue({ peaks: [] })
    api.issueMediaTicket.mockResolvedValue({ expires_in: 300 })
    api.mediaUrl.mockReturnValue('/media/7')
    api.kbStatus.mockResolvedValue({ pushed: false })
    const stubs = { TranscriptVersions: { render: () => h('div') } }
    const wrapper = mount(TranscriptView, { global: { plugins: [i18n()], components: { RouterLink }, stubs } })
    await flushPromises()

    const dock = wrapper.get('.transcript-player-dock')
    expect(dock.classes()).toEqual(expect.arrayContaining(['sticky', 'top-0']))
    expect(dock.find('video').exists()).toBe(true)
    // jsdom lays nothing out: the classes are what carries the narrow layout.
    const cell = wrapper.findComponent(SegmentTable).get('.segment-text-cell')
    expect(cell.classes()).toEqual(expect.arrayContaining(['basis-full', 'sm:flex-1']))
    expect(wrapper.get('.segment-time').element.tagName).toBe('BUTTON')
  })
})
