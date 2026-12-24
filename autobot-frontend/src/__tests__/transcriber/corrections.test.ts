// Copyright 2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// Correcting a transcript: conflicts, splitting, versions, people, and leaving with unsaved text.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { h, markRaw, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import AiAnalysisPanel from '@/components/transcriber/AiAnalysisPanel.vue'
import CommitSelect from '@/components/transcriber/CommitSelect.vue'
import ProjectSpeakers from '@/components/transcriber/ProjectSpeakers.vue'
import SegmentTable from '@/components/transcriber/SegmentTable.vue'
import SpeakerSuggestions from '@/components/transcriber/SpeakerSuggestions.vue'
import UnsavedTextDialog from '@/components/transcriber/UnsavedTextDialog.vue'
import VideoPlayer from '@/components/transcriber/VideoPlayer.vue'
import WaveformPlayer from '@/components/transcriber/WaveformPlayer.vue'
import TranscriptView from '@/views/transcriber/TranscriptView.vue'

const api = {
  updateSegment: vi.fn(),
  listProjectSpeakers: vi.fn(),
  addProjectSpeakers: vi.fn(),
  removeProjectSpeaker: vi.fn(),
  speakerSuggestions: vi.fn(),
  linkSpeaker: vi.fn(),
  listVersions: vi.fn(),
  restoreVersion: vi.fn(),
  getRecording: vi.fn(),
  getTranscript: vi.fn(),
  getWaveform: vi.fn(),
  getAnalyses: vi.fn(),
  issueMediaTicket: vi.fn(),
  mediaUrl: (id: number) => `/media/${id}`,
}
vi.mock('@/composables/transcriber/useTranscriberApi', () => ({ useTranscriberApi: () => api }))

const fetchWithAuth = vi.fn()
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: (...args: unknown[]) => fetchWithAuth(...args) }))

const leaving: { guard?: () => Promise<boolean> } = {}
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { recordingId: '7' } }),
  onBeforeRouteLeave: (guard: () => Promise<boolean>) => { leaving.guard = guard },
}))

const handlers: Record<string, (value?: unknown) => void> = {}
const seekTo = vi.fn()
vi.mock('wavesurfer.js', () => ({
  default: {
    create: () => ({
      on: (name: string, handler: (value?: unknown) => void) => { handlers[name] = handler },
      load: async () => handlers.ready(),
      getDuration: () => 100,
      seekTo: (share: number) => seekTo(share),
      destroy: () => undefined,
    }),
  },
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const plugins = [i18n]
const segment = (id: number, text: string) => ({
  id, recording_id: 7, speaker_id: 1, start_time: id, end_time: id + 1, text, original_text: text,
  is_edited: false, is_overlap: false,
})
const SEGMENTS = [segment(1, 'one'), segment(2, 'two')]
const SPEAKERS = [{ id: 1, recording_id: 7, label: 'S1', display_name: 'Ada', language: null, project_speaker_id: null }]
const changed = () => new HttpError(409, 'Conflict', { detail: { code: 'changed' } })

beforeEach(() => {
  setActivePinia(createPinia())
  api.listProjectSpeakers.mockResolvedValue([])
})

function table(props: Record<string, unknown> = {}) {
  return mount(SegmentTable, {
    props: { segments: SEGMENTS as never, speakers: SPEAKERS as never, ...props },
    global: { plugins },
    attachTo: document.body,
  })
}

type Page = ReturnType<typeof mount>

async function type(wrapper: Page, text: string) {
  await wrapper.find('[data-segment-text="1"]').trigger('dblclick')
  await flushPromises()
  const box = wrapper.find<HTMLTextAreaElement>('.segment-edit-input')
  await box.setValue(text)
  await box.trigger('keydown', { key: 'Enter' })
  await flushPromises()
}

describe('a text that somebody else has changed', () => {
  it('is shown next to the typed one and written over only by a deliberate Enter', async () => {
    api.updateSegment.mockRejectedValueOnce(changed()).mockResolvedValueOnce({})
    const wrapper = table()
    await type(wrapper as Page, 'mine')
    expect(api.updateSegment).toHaveBeenLastCalledWith(1, 'mine', 'one')
    expect(wrapper.emitted('outdated')).toHaveLength(1)
    await wrapper.setProps({ segments: [segment(1, 'theirs'), SEGMENTS[1]] as never })

    await wrapper.find('.segment-edit-input').trigger('blur')
    await flushPromises()
    expect(api.updateSegment).toHaveBeenCalledTimes(1)
    expect(wrapper.find('.segment-unsaved').text()).toContain(en.transcriber.correct.conflict)
    expect(wrapper.find('.segment-unsaved q').text()).toBe('theirs')

    await wrapper.find('[data-segment-text="1"]').trigger('dblclick')
    await flushPromises()
    const box = wrapper.find<HTMLTextAreaElement>('.segment-edit-input')
    expect(box.element.value).toBe('mine')
    await box.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(api.updateSegment).toHaveBeenLastCalledWith(1, 'mine', 'theirs')
    expect(wrapper.find('.segment-unsaved').exists()).toBe(false)
    wrapper.unmount()
  })

  it('keeps the typed one in sight when its segment is gone', async () => {
    api.updateSegment.mockRejectedValue(changed())
    const wrapper = table()
    await type(wrapper as Page, 'mine')
    await wrapper.setProps({ segments: [SEGMENTS[1]] as never })
    expect(wrapper.find('.segment-orphans q').text()).toBe('mine')

    await wrapper.find('.segment-orphans button').trigger('click')
    expect(wrapper.find('.segment-orphans').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('a segment that no longer exists on the server', () => {
  it('has the page read the transcript again', async () => {
    api.updateSegment.mockRejectedValue(new HttpError(404, 'Not Found'))
    const wrapper = table()
    await type(wrapper as Page, 'mine')
    expect(wrapper.emitted('outdated')).toHaveLength(1)
    wrapper.unmount()
  })
})

describe('the words being spoken', () => {
  const word = (text: string, start: number) => ({ word: text, start, end: start + 1 })

  it.each([
    ['one  two', ['one', 'two'], 'two'],
    ['\u4F60\u597D\u5417', ['\u4F60\u597D', '\u5417'], '\u5417'],
  ])('are marked in the spacing the text has: %s', (text, words, spoken) => {
    const row = { ...segment(0, text), end_time: 5, words: words.map((value, index) => word(value, index)) }
    const wrapper = table({ segments: [row], playback: markRaw({ time: ref(1.5) }) })
    expect(wrapper.find('.segment-text').element.textContent).toBe(text)
    expect(wrapper.find('.segment-word-active').text()).toBe(spoken)
    wrapper.unmount()
  })

  it('are not marked once a correction has changed the text', () => {
    const wrapper = table({ segments: [{ ...segment(0, 'one three'), words: [word('one', 0), word('two', 1)] }] })
    expect(wrapper.find('.segment-word').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('splitting', () => {
  it('counts characters the way the server does, and sends the text they were counted in', async () => {
    const text = '\u{1F44B} hello there'
    const wrapper = table({ segments: [segment(1, text)] })
    await wrapper.find('.segment-split').trigger('click')
    await flushPromises()
    const cursor = text.indexOf('there')
    wrapper.find<HTMLTextAreaElement>('.segment-split-input').element.setSelectionRange(cursor, cursor)
    await wrapper.find('.segment-split').trigger('click')

    expect(wrapper.emitted('split')).toEqual([[1, cursor - 1, text]])
    wrapper.unmount()
  })

  it('waits until typed text is saved', async () => {
    api.updateSegment.mockRejectedValue(new Error('offline'))
    const wrapper = table()
    await type(wrapper as Page, 'mine')
    expect(wrapper.find('.segment-split').attributes('disabled')).toBeDefined()
    expect(wrapper.find('.segment-join').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('is not offered, and no text can be edited, while the transcript is locked', async () => {
    const wrapper = table({ locked: true })
    await wrapper.find('[data-segment-text="1"]').trigger('dblclick')
    expect(wrapper.find('.segment-edit-input').exists()).toBe(false)
    expect(wrapper.find('.segment-split').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('CommitSelect', () => {
  function select() {
    const wrapper = mount(CommitSelect, {
      props: { value: '1' },
      slots: { default: () => [h('option', { value: '1' }, 'One'), h('option', { value: '2' }, 'Two')] },
    })
    return { wrapper, box: wrapper.find('select') }
  }

  it('reports a choice made with the pointer at once', async () => {
    const { wrapper, box } = select()
    await box.trigger('pointerdown')
    await box.setValue('2')
    expect(wrapper.emitted('commit')).toEqual([['2']])
  })

  it.each(['Enter', 'blur'])('reports a choice made with the keyboard on %s', async (end) => {
    const { wrapper, box } = select()
    await box.trigger('keydown', { key: 'ArrowDown' })
    await box.setValue('2')
    expect(wrapper.emitted('commit')).toBeUndefined()
    await (end === 'blur' ? box.trigger('blur') : box.trigger('keydown', { key: end }))
    expect(wrapper.emitted('commit')).toEqual([['2']])
  })

  it('goes back to the saved value on Escape', async () => {
    const { wrapper, box } = select()
    await box.trigger('keydown', { key: 'ArrowDown' })
    await box.setValue('2')
    await box.trigger('keydown', { key: 'Escape' })
    await box.trigger('blur')
    expect(wrapper.emitted('commit')).toBeUndefined()
    expect(box.element.value).toBe('1')
  })
})

describe('people', () => {
  const suggestion = {
    speaker_id: 1, project_speaker_id: 9, name: 'Ann', shared_with: [],
    turns: [{ segment_id: 2, text: 'Ann, please', start_time: 4 }],
  }
  const suggestions = () =>
    mount(SpeakerSuggestions, { props: { recordingId: 7, speakers: SPEAKERS as never }, global: { plugins } })

  it('links a suggested name only when it is confirmed', async () => {
    api.speakerSuggestions.mockResolvedValueOnce([suggestion]).mockResolvedValue([])
    api.linkSpeaker.mockResolvedValue({})
    const wrapper = suggestions()
    await flushPromises()
    expect(api.linkSpeaker).not.toHaveBeenCalled()
    await wrapper.find('.suggestion-confirm').trigger('click')
    await flushPromises()

    expect(api.linkSpeaker).toHaveBeenCalledExactlyOnceWith(1, 9, true)
    expect(wrapper.emitted('changed')).toHaveLength(1)
    expect(wrapper.find('.suggestion-confirm').exists()).toBe(false)
  })

  it('says so when a suggestion is refused', async () => {
    api.speakerSuggestions.mockResolvedValue([suggestion])
    api.linkSpeaker.mockRejectedValue(new HttpError(409))
    const wrapper = suggestions()
    await flushPromises()
    await wrapper.find('.suggestion-confirm').trigger('click')
    await flushPromises()

    expect(wrapper.emitted('changed')).toBeUndefined()
    expect(wrapper.text()).toContain(en.transcriber.suggestions.failed)
  })

  it('adds one person per line and removes one only after a confirmation', async () => {
    api.listProjectSpeakers.mockResolvedValue([{ id: 5, project_id: 1, name: 'Ann' }])
    const wrapper = mount(ProjectSpeakers, { props: { projectId: 1 }, global: { plugins } })
    await flushPromises()
    await wrapper.find('textarea').setValue('Ben\n\n Eve ')
    await wrapper.findAll('button').at(-1)!.trigger('click')
    await flushPromises()
    expect(api.addProjectSpeakers).toHaveBeenCalledExactlyOnceWith(1, ['Ben', 'Eve'])

    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    await wrapper.find('.remove-person').trigger('click')
    expect(api.removeProjectSpeaker).not.toHaveBeenCalled()
    await wrapper.find('.remove-person').trigger('click')
    await flushPromises()
    expect(api.removeProjectSpeaker).toHaveBeenCalledExactlyOnceWith(5)
    confirm.mockRestore()
  })
})

describe('typed text on the page', () => {
  async function pageWithRefusedText() {
    const recording = { id: 7, project_id: 1, filename: 'a.mp3', status: 'complete', has_transcript: true }
    api.getRecording.mockResolvedValue(recording)
    api.getTranscript.mockResolvedValue({ recording, speakers: SPEAKERS, segments: SEGMENTS })
    api.getWaveform.mockResolvedValue({ peaks: [] })
    api.issueMediaTicket.mockRejectedValue(new Error('no player in this test'))
    api.listVersions.mockResolvedValue([
      { version: 3, is_current: true, engine_used: null },
      { version: 2, is_current: false, engine_used: null },
    ])
    api.restoreVersion.mockResolvedValue({})
    api.updateSegment.mockRejectedValue(new Error('offline'))
    const names = ['SpeakersPanel', 'SpeakerSuggestions', 'RecordingNotices', 'UnsavedTextDialog']
    const wrapper = mount(TranscriptView, {
      global: { plugins, stubs: Object.fromEntries(names.map((name) => [name, true])) },
      attachTo: document.body,
    })
    await flushPromises()
    await type(wrapper as Page, 'mine')
    const dialog = wrapper.findComponent(UnsavedTextDialog)
    const answer = async (discard: boolean) => {
      dialog.vm.$emit('answer', discard)
      await flushPromises()
    }
    return { wrapper, dialog, answer }
  }

  it('is given up for another version only after a question', async () => {
    const { wrapper, dialog, answer } = await pageWithRefusedText()
    // stored as 3 and 2, shown as the second and the first one there is
    const labels = wrapper.findAll('.transcript-versions li').map((item) => item.find('span').text())
    expect(labels).toEqual(['Version 2', 'Version 1'])
    await wrapper.find('.restore-version').trigger('click')
    await flushPromises()
    expect(dialog.props('texts')).toEqual(['mine'])
    await answer(false)
    expect(api.restoreVersion).not.toHaveBeenCalled()
    expect(wrapper.find('.segment-unsaved').exists()).toBe(true)

    await wrapper.find('.restore-version').trigger('click')
    await flushPromises()
    await answer(true)
    expect(api.restoreVersion).toHaveBeenCalledExactlyOnceWith(7, 2)
    expect(wrapper.find('.segment-unsaved').exists()).toBe(false)
    expect(api.getTranscript).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('cannot be typed while another version is being put in its place', async () => {
    const { wrapper, answer } = await pageWithRefusedText()
    const locked = () => wrapper.findComponent(SegmentTable).props('locked')
    let refuse!: (reason: Error) => void
    api.restoreVersion.mockReturnValue(new Promise((_resolve, reject) => { refuse = reject }))
    await wrapper.find('.restore-version').trigger('click')
    await flushPromises()
    await answer(true)
    expect(locked()).toBe(true)

    refuse(new Error('offline'))
    await flushPromises()
    expect(locked()).toBe(false)
    expect(wrapper.text()).toContain(en.transcriber.versions.failed)
    wrapper.unmount()
  })

  it('holds the user on the page until they decide', async () => {
    const { wrapper, answer } = await pageWithRefusedText()
    const closing = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(closing)
    expect(closing.defaultPrevented).toBe(true)

    const stay = leaving.guard!()
    await flushPromises()
    await answer(false)
    expect(await stay).toBe(false)
    const leave = leaving.guard!()
    await flushPromises()
    await answer(true)
    expect(await leave).toBe(true)
    wrapper.unmount()
  })
})

describe('UnsavedTextDialog', () => {
  it('shows the text and answers what its two buttons say', async () => {
    const BaseModal = { template: '<div><slot /><slot name="actions" /></div>' }
    const wrapper = mount(UnsavedTextDialog, { props: { texts: ['mine'] }, global: { plugins, stubs: { BaseModal } } })
    expect(wrapper.find('textarea').element.value).toBe('mine')
    await wrapper.find('.unsaved-keep').trigger('click')
    await wrapper.find('.unsaved-discard').trigger('click')
    expect(wrapper.emitted('answer')).toEqual([[false], [true]])
  })
})

describe('what is shown is what is used', () => {
  it('offers no export of the stored analysis while a cut-off new one is shown', async () => {
    api.getAnalyses.mockResolvedValue([{ action: 'key_facts', content: 'stored', missing: [], outdated: false }])
    const wrapper = mount(AiAnalysisPanel, {
      props: { recordingId: 7, filename: 'a.mp3', segments: [], open: true },
      global: { plugins },
    })
    await flushPromises()
    const button = (label: string) => wrapper.findAll('button').find((b) => b.text() === label)
    await wrapper.find('.ai-saved button').trigger('click')
    expect(button(en.transcriber.ai.exportDocx)).toBeDefined()

    fetchWithAuth.mockResolvedValue(new Response('data: {"content":"partial"}\n\ndata: {"error":"cut off"}\n\n'))
    await button(en.transcriber.ai.keyFacts)!.trigger('click')
    await vi.waitFor(() => expect(wrapper.text()).toContain('cut off'))
    await flushPromises()

    expect(wrapper.find('.ai-result').text()).toBe('partial')
    expect(button(en.transcriber.ai.exportDocx)).toBeUndefined()
  })

  it('goes back to the position when the player has to load the video again', () => {
    const wrapper = mount(VideoPlayer, { props: { videoUrl: '/media/7' }, global: { plugins } })
    const video = wrapper.find('video').element
    Object.defineProperty(video, 'currentTime', { value: 40, writable: true })
    const load = vi.fn(() => { video.currentTime = 0 }) // what a browser does
    video.load = load
    ;(wrapper.vm as unknown as { reload: () => void }).reload()
    expect(load).toHaveBeenCalledOnce()
    expect(video.currentTime).toBe(40)
    wrapper.unmount()
  })

  it('goes back to the position when the player has to load the audio again', async () => {
    const wrapper = mount(WaveformPlayer, { props: { audioUrl: '/media/7' }, global: { plugins } })
    await vi.waitFor(() => expect(handlers.timeupdate).toBeDefined())
    await flushPromises()
    handlers.timeupdate(40)
    await (wrapper.vm as unknown as { reload: () => Promise<void> }).reload()
    expect(seekTo).toHaveBeenCalledExactlyOnceWith(0.4)
    wrapper.unmount()
  })
})
