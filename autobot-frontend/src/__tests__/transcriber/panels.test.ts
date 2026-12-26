// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The panels of the transcript page are mounted and work there (#22861). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import { BaseDropdownMenu } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import ExportMenu from '@/components/transcriber/ExportMenu.vue'
import KbPushButton from '@/components/transcriber/KbPushButton.vue'
import AiAnalysisPanel from '@/components/transcriber/AiAnalysisPanel.vue'
import SpeakerLabel from '@/components/transcriber/SpeakerLabel.vue'
import RerunDialog from '@/components/transcriber/RerunDialog.vue'
import TranscriptView from '@/views/transcriber/TranscriptView.vue'

const api = {
  getRecording: vi.fn(),
  getTranscript: vi.fn(),
  getWaveform: vi.fn(),
  issueMediaTicket: vi.fn(),
  mediaUrl: vi.fn(),
  kbStatus: vi.fn(),
  getAnalyses: vi.fn(),
  exportRecording: vi.fn(),
  updateSpeaker: vi.fn(),
}
vi.mock('@/composables/transcriber/useTranscriberApi', () => ({ useTranscriberApi: () => api }))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { recordingId: '7' } }),
  onBeforeRouteLeave: () => undefined,
}))
const saveBlob = vi.fn()
vi.mock('@autobot/ui', async (original) => ({
  ...(await original<typeof import('@autobot/ui')>()),
  saveBlob: (...args: unknown[]) => saveBlob(...args),
}))

const i18n = () => createI18n({ legacy: false, locale: 'en', messages: { en } })
const RouterLink = { name: 'RouterLink', props: ['to'], template: '<a><slot /></a>' }
const recording = {
  id: 7, project_id: 1, filename: 'meeting.mp3', duration: 10, status: 'complete', has_transcript: true,
  failure_stage: 'KnowledgeBase', failure_reason: 'server text',
}
const speakers = [{ id: 1, recording_id: 7, label: 'A', display_name: 'Alice', language: null }]
const segments = [
  { id: 1, recording_id: 7, speaker_id: 1, start_time: 0, end_time: 5, text: 'Hello', original_text: 'Hello', is_edited: false, is_overlap: false },
]

beforeEach(() => {
  setActivePinia(createPinia())
  saveBlob.mockClear()
  api.getRecording.mockResolvedValue(recording)
  api.getTranscript.mockResolvedValue({ recording, speakers, segments })
  api.getWaveform.mockResolvedValue({ peaks: [] })
  api.issueMediaTicket.mockRejectedValue(new Error('no player in this test'))
  api.kbStatus.mockResolvedValue({ pushed: false })
  api.getAnalyses.mockResolvedValue([])
  api.updateSpeaker.mockResolvedValue({})
})

describe('the transcript page mounts its panels', () => {
  it('shows the knowledge base push, the export menu, the speaker label and, on request, the analysis', async () => {
    const wrapper = mount(TranscriptView, {
      global: { plugins: [i18n()], components: { RouterLink }, stubs: { SpeakersPanel: true, SpeakerSuggestions: true, TranscriptVersions: true } },
    })
    await flushPromises()

    expect(wrapper.findComponent(KbPushButton).props('addFailed')).toBe(true)
    expect(wrapper.text()).toContain(en.transcriber.kbPush.handoverFailed)
    expect(wrapper.text()).not.toContain('server text')
    expect(wrapper.findComponent(ExportMenu).props('filename')).toBe('meeting.mp3')
    expect(wrapper.findComponent(SpeakerLabel).props('name')).toBe('Alice')
    await wrapper.find('.ai-open').trigger('click')
    expect(wrapper.findComponent(AiAnalysisPanel).exists()).toBe(true)
  })
})

describe('a recording that did not get a transcript', () => {
  it('says why in the reader\'s words and offers to run it again', async () => {
    api.getRecording.mockResolvedValue({
      ...recording, status: 'error', has_transcript: false, failure_stage: 'QueueUnavailable',
    })
    const wrapper = mount(TranscriptView, { global: { plugins: [i18n()], components: { RouterLink } } })
    await flushPromises()

    expect(wrapper.text()).toContain(en.transcriber.rerun.queueUnavailable)
    expect(wrapper.find('.transcript-title').classes()).toContain('break-all')
    expect(wrapper.text()).not.toContain('server text')
    expect(wrapper.findComponent(RouterLink).props('to')).toEqual({
      name: 'transcriber-project-detail',
      params: { projectId: '1' },
    })
    await wrapper.find('.transcript-rerun').trigger('click')
    expect(wrapper.findComponent(RerunDialog).props('recording')).toMatchObject({ id: 7 })
  })
})

describe('ExportMenu', () => {
  const menu = () => mount(ExportMenu, { props: { recordingId: 7, filename: 'meeting.mp3' }, global: { plugins: [i18n()] } })

  it('opens from a keyboard-reachable button that says it has a menu', () => {
    const trigger = menu().find('button')
    expect(trigger.attributes('aria-haspopup')).toBe('menu')
    expect(trigger.text()).toBe(en.transcriber.export.menu)
  })

  it('saves the chosen format', async () => {
    api.exportRecording.mockResolvedValue(new Response('file'))
    const wrapper = menu()
    wrapper.findComponent(BaseDropdownMenu).vm.$emit('select', 'srt')
    await flushPromises()

    expect(api.exportRecording).toHaveBeenCalledWith(7, 'srt')
    expect(saveBlob).toHaveBeenCalledWith(expect.anything(), 'meeting.mp3.srt')
  })

  it('saves nothing and says so when the server refuses', async () => {
    api.exportRecording.mockResolvedValue(new Response('{"detail":"no"}', { status: 404 }))
    const wrapper = menu()
    wrapper.findComponent(BaseDropdownMenu).vm.$emit('select', 'pdf')
    await flushPromises()

    expect(saveBlob).not.toHaveBeenCalled()
    expect(wrapper.find('[role="alert"]').text()).toBe(en.transcriber.ai.exportFailed)
  })
})

describe('SpeakerLabel', () => {
  const label = () =>
    mount(SpeakerLabel, {
      props: { speaker: speakers[0], name: 'Alice' },
      global: { plugins: [i18n()] },
      attachTo: document.body,
    })

  it('renames by keyboard and returns the focus to the name', async () => {
    const wrapper = label()
    await wrapper.find('.speaker-chip').trigger('click') // Enter and Space click a button
    await wrapper.find('input').setValue('Anna')
    await wrapper.find('input').trigger('keydown', { key: 'Enter' })
    await flushPromises()

    expect(api.updateSpeaker).toHaveBeenCalledExactlyOnceWith(1, 'Anna')
    expect(wrapper.emitted('renamed')).toHaveLength(1)
    expect(document.activeElement).toBe(wrapper.find('.speaker-chip').element)
  })

  it('keeps the old name on Escape', async () => {
    const wrapper = label()
    await wrapper.find('.speaker-chip').trigger('click')
    await wrapper.find('input').setValue('Anna')
    await wrapper.find('input').trigger('keydown', { key: 'Escape' })
    await flushPromises()

    expect(api.updateSpeaker).not.toHaveBeenCalled()
    expect(wrapper.find('.speaker-chip').text()).toBe('Alice')
  })

  it('says so when the name cannot be saved', async () => {
    api.updateSpeaker.mockRejectedValue(new Error('offline'))
    const wrapper = label()
    await wrapper.find('.speaker-chip').trigger('click')
    await wrapper.find('input').setValue('Anna')
    await wrapper.find('input').trigger('blur')
    await flushPromises()

    expect(wrapper.find('[role="alert"]').text()).toBe(en.transcriber.speaker.failed)
  })
})
