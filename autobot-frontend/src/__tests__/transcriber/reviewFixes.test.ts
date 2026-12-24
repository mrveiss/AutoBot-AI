// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { defineComponent, h, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import RerunDialog from '@/components/transcriber/RerunDialog.vue'
import AiAnalysisPanel from '@/components/transcriber/AiAnalysisPanel.vue'
import { useMediaPlayback } from '@/composables/transcriber/useMediaPlayback'

const api = {
  rerunRecording: vi.fn(),
  getAnalyses: vi.fn(),
  exportRecording: vi.fn(),
  issueMediaTicket: vi.fn(),
  mediaUrl: (id: number) => `/media/${id}`,
}
vi.mock('@/composables/transcriber/useTranscriberApi', () => ({ useTranscriberApi: () => api }))

const saveBlob = vi.fn()
vi.mock('@autobot/ui', async (original) => ({
  ...(await original<typeof import('@autobot/ui')>()),
  saveBlob: (...args: unknown[]) => saveBlob(...args),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const modal = { BaseModal: { template: '<div><slot /><slot name="actions" /></div>' } }

beforeEach(() => {
  vi.clearAllMocks()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('running a corrected recording again', () => {
  it('asks for confirmation on the real refusal and then sends it', async () => {
    const refusal = new HttpError(409, 'Conflict', { detail: { code: 'confirm_corrections' } })
    api.rerunRecording.mockRejectedValueOnce(refusal).mockResolvedValueOnce({ id: 1 })
    const wrapper = mount(RerunDialog, {
      props: { recording: { id: 1 } as never },
      global: { plugins: [i18n], stubs: modal },
    })

    await wrapper.find('button.btn-primary').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(en.transcriber.rerun.confirmCorrections)

    await wrapper.find('button.btn-primary').trigger('click')
    await flushPromises()
    expect(api.rerunRecording).toHaveBeenLastCalledWith(1, expect.objectContaining({ confirm: true }))
  })

  it('says a live run is busy rather than failed', async () => {
    api.rerunRecording.mockRejectedValue(new HttpError(409, 'Conflict', { detail: { code: 'already_running' } }))
    const wrapper = mount(RerunDialog, {
      props: { recording: { id: 1 } as never },
      global: { plugins: [i18n], stubs: modal },
    })

    await wrapper.find('button.btn-primary').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(en.transcriber.rerun.busy)
  })
})

describe('stored analyses', () => {
  const row = { action: 'key_facts', content: 'The pump was chosen.', missing: [], outdated: false }

  function panel() {
    api.getAnalyses.mockResolvedValue([row])
    return mount(AiAnalysisPanel, {
      props: { recordingId: 1, filename: 'meeting.wav', segments: [], open: true },
      global: { plugins: [i18n] },
    })
  }

  async function showKeyFacts(wrapper: ReturnType<typeof panel>) {
    await flushPromises()
    await wrapper.find('.ai-saved button').trigger('click')
  }

  it('are shown and exported without being generated again', async () => {
    api.exportRecording.mockResolvedValue(new Response('file'))
    const wrapper = panel()
    await showKeyFacts(wrapper)
    expect(wrapper.find('.ai-result').text()).toContain(row.content)

    const button = wrapper.findAll('button').find((b) => b.text() === en.transcriber.ai.exportDocx)
    await button!.trigger('click')
    await flushPromises()
    expect(saveBlob).toHaveBeenCalledWith(expect.anything(), 'meeting.wav.docx')
  })

  it('saves nothing when the export is refused', async () => {
    api.exportRecording.mockResolvedValue(new Response('{"detail":"no"}', { status: 404 }))
    const wrapper = panel()
    await showKeyFacts(wrapper)

    const button = wrapper.findAll('button').find((b) => b.text() === en.transcriber.ai.exportPdf)
    await button!.trigger('click')
    await flushPromises()

    expect(saveBlob).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain(en.transcriber.ai.exportFailed)
  })
})

describe('playback tickets', () => {
  function host() {
    let playback!: ReturnType<typeof useMediaPlayback>
    const wrapper = mount(
      defineComponent({
        setup() {
          playback = useMediaPlayback(ref(5))
          return () => h('div')
        },
      }),
    )
    return { wrapper, playback }
  }

  it('renews before expiry and keeps the same address', async () => {
    vi.useFakeTimers()
    api.issueMediaTicket.mockResolvedValue({ expires_in: 100 })
    const { wrapper, playback } = host()
    await flushPromises()
    expect(playback.mediaUrl.value).toBe('/media/5')

    await vi.advanceTimersByTimeAsync(50_000)

    expect(api.issueMediaTicket).toHaveBeenCalledTimes(2)
    expect(playback.mediaUrl.value).toBe('/media/5')
    wrapper.unmount()
  })

  it('reports a refusal', async () => {
    api.issueMediaTicket.mockRejectedValue(new HttpError(401))
    const { wrapper, playback } = host()
    await flushPromises()

    expect(playback.refused.value).toBe(true)
    expect(playback.mediaUrl.value).toBe('')
    wrapper.unmount()
  })
})
