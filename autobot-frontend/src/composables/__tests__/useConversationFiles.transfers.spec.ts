// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Chat file transfers through the real API client: a refusal is not a file (#24278), and the upload bar follows
// the bytes on the wire (#24279). Only the network is stood in: `fetch`, and the XHR an upload goes over.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { showToast } = vi.hoisted(() => ({ showToast: vi.fn() }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast }) }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ logout: vi.fn() }) }))
vi.mock('@/utils/orgContext', () => ({ getRequestCompanyId: () => '' }))
vi.mock('@/utils/authToken', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/utils/authToken')>()),
  readStoredAuthToken: () => 'live-jwt',
}))
vi.mock('@/i18n', () => ({ default: { global: { t: (key: string) => `t:${key}` } } }))

import apiClient from '@/utils/ApiClient'
import { useConversationFiles } from '../useConversationFiles'
import { useEvolution } from '../useEvolution'

const JSON_TYPE = { 'content-type': 'application/json' }
const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: JSON_TYPE })
const refusal = (status: number, detail?: string) => reply(detail ? { detail } : {}, status)

const listed = (mime: string) => ({
  files: [{ file_id: 'f1', filename: 'a.bin', original_filename: 'a.bin', size: 3, mime_type: mime, uploaded_at: '2026-10-31T10:00:00Z', uploaded_by: 'alice' }],
  total_files: 1,
  total_size: 3,
})

/** An upload on the wire: the test says how much was sent and what the server answered. */
class FakeXhr {
  static sent: FakeXhr[] = []
  upload: { onprogress?: (event: ProgressEvent) => void } = {}
  requestHeaders: Record<string, string> = {}
  withCredentials = false
  responseType = ''
  status = 0
  statusText = ''
  response: unknown = null
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null
  open = vi.fn()
  abort = vi.fn()
  setRequestHeader(name: string, value: string) {
    this.requestHeaders[name] = value
  }
  send() {
    FakeXhr.sent.push(this)
  }
  getAllResponseHeaders() {
    return 'content-type: application/json\r\n'
  }
  progress(loaded: number, total: number) {
    this.upload.onprogress?.({ loaded, total, lengthComputable: true } as ProgressEvent)
  }
  answer(status: number, body: unknown) {
    this.status = status
    this.response = JSON.stringify(body)
    this.onload?.()
  }
}

const fetchMock = vi.fn()
let tab: { location: { href: string }; close: ReturnType<typeof vi.fn> }

beforeEach(() => {
  FakeXhr.sent = []
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  vi.stubGlobal('XMLHttpRequest', FakeXhr)
  tab = { location: { href: '' }, close: vi.fn() }
  vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
  window.URL.createObjectURL = vi.fn(() => 'blob:x')
  window.URL.revokeObjectURL = vi.fn()
})

afterEach(() => vi.unstubAllGlobals())

/** The panel's files, listed; every later fetch is answered by `download`, and the preview route by `preview`. */
async function loaded(mime: string, download: () => Response, preview: () => Response = () => reply(null)) {
  fetchMock.mockImplementation(async (url: string) => {
    if (url.includes('/list')) return reply(listed(mime))
    return url.includes('/preview/') ? preview() : download()
  })
  const files = useConversationFiles('s1')
  await files.loadFiles()
  return files
}

describe('a refused file is not saved or shown as the file (#24278)', () => {
  it.each([
    ['the server reason', refusal(404, 'File not found'), 'File not found'],
    ['the translated text when it gave none', refusal(403), 't:chat.conversationFiles.downloadFailed'],
  ])('a refused download saves nothing and shows %s', async (_name, answer, shown) => {
    const files = await loaded('application/pdf', () => answer)
    await files.downloadFile('f1', 'a.bin')
    expect(window.URL.createObjectURL).not.toHaveBeenCalled()
    expect(files.error.value).toBe(shown)
  })

  it('a refused preview closes its tab and shows the reason', async () => {
    const files = await loaded('application/pdf', () => refusal(404, 'File not found'))
    await files.previewFile('f1')
    expect(tab.close).toHaveBeenCalled()
    expect(tab.location.href).toBe('')
    expect(window.URL.createObjectURL).not.toHaveBeenCalled()
    expect(files.error.value).toBe('File not found')
  })

  it('keeps that reason for a text file whose preview route was refused too', async () => {
    const gone = () => refusal(404, 'File not found')
    const files = await loaded('text/plain', gone, gone)
    await files.previewFile('f1')
    expect(tab.close).toHaveBeenCalled()
    expect(files.error.value).toBe('File not found')
  })

  it('a refused evolution export saves nothing and says why, leaving the charts their data', async () => {
    fetchMock.mockImplementation(async () => refusal(500, 'Export is not available'))
    const evolution = useEvolution('source-1')
    await evolution.exportData('csv')
    expect(window.URL.createObjectURL).not.toHaveBeenCalled()
    expect(showToast).toHaveBeenCalledWith('Export is not available', 'error')
    expect(evolution.error.value).toBeNull()
  })

  it('a refused chat export is an error, not a Blob', async () => {
    fetchMock.mockImplementation(async () => refusal(404, 'Session not found'))
    await expect(apiClient.exportChatSession('s1')).rejects.toMatchObject({ status: 404 })
  })
})

describe('the upload bar follows the bytes that were sent (#24279)', () => {
  const batch = () => [new File(['a'.repeat(10)], 'a.txt'), new File(['b'.repeat(30)], 'b.txt')]
  const sent = (count: number) => vi.waitFor(() => expect(FakeXhr.sent).toHaveLength(count))

  it('shows how much of the batch is on its way, and sends the sign-in', async () => {
    const files = await loaded('text/plain', () => reply(null))
    const done = files.uploadFiles(batch())
    await sent(1)
    FakeXhr.sent[0].progress(40, 100)
    expect(files.uploadProgress.value).toBe(10)
    expect(FakeXhr.sent[0].requestHeaders.Authorization).toBe('Bearer live-jwt')
    expect(FakeXhr.sent[0].requestHeaders['Content-Type']).toBeUndefined()
    FakeXhr.sent[0].answer(200, { success: true })
    await sent(2)
    FakeXhr.sent[1].progress(60, 100)
    expect(files.uploadProgress.value).toBe(70)
    FakeXhr.sent[1].answer(200, { success: true })
    expect(await done).toBe(true)
    expect(files.uploadProgress.value).toBe(100)
  })

  it('keeps the server reason for a refused upload', async () => {
    const files = await loaded('text/plain', () => reply(null))
    const done = files.uploadFiles([new File(['x'], 'a.txt')])
    await sent(1)
    FakeXhr.sent[0].answer(415, { detail: 'File type not allowed' })
    expect(await done).toBe(false)
    expect(files.error.value).toBe('a.txt: File type not allowed')
  })
})
