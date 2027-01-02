// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** What the open canvas writes back, when it writes nothing, and what it reads after lost events (#24556). */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia, type Pinia } from 'pinia'

const api = vi.hoisted(() => ({ call: vi.fn(), put: vi.fn() }))
// What the typed `call` answers, by method: the canvas read and the cell create.
const get = vi.hoisted(() => vi.fn())
const post = vi.hoisted(() => vi.fn())
vi.mock('@/plugins/api', () => ({ useApiClient: () => api }))
const subscribe = vi.hoisted(() => vi.fn(() => () => undefined))
vi.mock('@/composables/useEventBus', () => ({
  default: () => ({ subscribe, connect: vi.fn(), disconnect: vi.fn(), isConnected: { value: true } }),
}))

import CanvasView from './CanvasView.vue'
import CanvasPanel from './CanvasPanel.vue'
import { useCanvasStore } from '@/stores/useCanvasStore'
import { CANVAS_AUTOSAVE_DEBOUNCE_MS } from '@/constants/canvas'
import { CANVAS_AUTOSAVE_MAX_WAIT_MS } from '@/composables/useCanvasAutoSave'

const cell = { id: 'a1', position: 4, type: 'text', content: 'held', state: 'committed', owner: 'user', version: 1, created_at: 'x', updated_at: 'y' }
const reply = { canvas: { id: 'cv-1', title: 'T', undo_cursor: 0, updated_at: 'y' }, cells: [cell] }
const never = () => new Promise<never>(() => undefined)

let pinia: Pinia
let mounted: ReturnType<typeof mount> | null = null

async function open() {
  mounted = mount(CanvasView, {
    props: { canvasId: 'cv-1' },
    global: {
      plugins: [pinia],
      stubs: { CanvasSplitLayout: { template: '<div><slot name="canvas" /></div>' }, CanvasPanel: true },
    },
  })
  await flushPromises()
  return mounted
}

const settle = () => vi.advanceTimersByTimeAsync(CANVAS_AUTOSAVE_DEBOUNCE_MS + 100)

describe('CanvasView autosave', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    pinia = createPinia()
    setActivePinia(pinia)
    for (const mock of [api.call, api.put, get, post]) mock.mockReset()
    api.call.mockImplementation((method: string) => (method === 'get' ? get() : post()))
    api.put.mockResolvedValue({})
    // The store is shared: it still holds this canvas from an earlier visit.
    useCanvasStore().setCanvas({ id: 'cv-1', title: 'T', cells: [], version: 1, updatedAt: '' })
  })

  afterEach(() => {
    mounted?.unmount()
    vi.useRealTimers()
  })

  async function editAndSettle() {
    useCanvasStore().addCell('user')
    await settle()
  }

  it('writes nothing before the document has been read', async () => {
    get.mockImplementation(never)
    await open()
    await editAndSettle()
    expect(api.put).not.toHaveBeenCalled()
    expect(post).not.toHaveBeenCalled()
  })

  it('writes nothing after the read failed', async () => {
    get.mockRejectedValue(new Error('down'))
    await open()
    await editAndSettle()
    expect(api.put).not.toHaveBeenCalled()
    expect(post).not.toHaveBeenCalled()
  })

  it('drops the answer of a read that a later one replaced, and writes nothing from it', async () => {
    let answerFirst: (value: unknown) => void = () => undefined
    get.mockImplementationOnce(() => new Promise(resolve => { answerFirst = resolve }))
    get.mockRejectedValueOnce(new Error('down'))
    const wrapper = await open()

    wrapper.findComponent(CanvasPanel).vm.$emit('retry-load')
    await flushPromises()
    answerFirst(reply)
    await flushPromises()
    expect(useCanvasStore().cells).toEqual([])
    await editAndSettle()

    expect(api.put).not.toHaveBeenCalled()
    expect(post).not.toHaveBeenCalled()
  })

  it('does not write back a document nobody changed', async () => {
    get.mockResolvedValue(reply)
    await open()
    expect(useCanvasStore().cells.map(c => c.content)).toEqual(['held'])

    useCanvasStore().isDirty = true
    await settle()

    expect(api.put).not.toHaveBeenCalled()
    expect(post).not.toHaveBeenCalled()
  })

  it('writes the changed cell in the shape the route takes', async () => {
    get.mockResolvedValue(reply)
    await open()

    useCanvasStore().updateCellContent('a1', 'edited')
    await settle()

    expect(api.put).toHaveBeenCalledWith('/api/canvas/cv-1', {
      cells: [{ id: 'a1', position: 4, content: 'edited', type: 'text' }],
    })
    expect(useCanvasStore().isDirty).toBe(false)
  })

  it('saves an edit within the longest wait while agent updates keep coming', async () => {
    get.mockResolvedValue(reply)
    await open()
    const store = useCanvasStore()

    store.updateCellContent('a1', 'edited')
    const step = CANVAS_AUTOSAVE_DEBOUNCE_MS / 2
    for (let seq = 1; seq * step <= CANVAS_AUTOSAVE_MAX_WAIT_MS; seq++) {
      store.upsertStreamCell({ cellId: 'agent-1', seq, content: `part ${seq}`, state: 'streaming', owner: 'agent' })
      await vi.advanceTimersByTimeAsync(step)
    }

    expect(api.put).toHaveBeenCalledWith('/api/canvas/cv-1', {
      cells: [{ id: 'a1', position: 4, content: 'edited', type: 'text' }],
    })
  })

  it('creates a new cell once and takes the id the server gave it', async () => {
    get.mockResolvedValue(reply)
    post.mockResolvedValue({ ...cell, id: 'server-2', content: '' })
    await open()

    await editAndSettle()
    await settle()

    expect(post).toHaveBeenCalledTimes(1)
    expect(api.call).toHaveBeenCalledWith('get', '/api/canvas/{canvas_id}', { path: { canvas_id: 'cv-1' } })
    expect(api.call).toHaveBeenCalledWith('post', '/api/canvas/{canvas_id}/cells', {
      path: { canvas_id: 'cv-1' },
      body: { type: 'text', content: '', position: 5, rich_payload: null },
    })
    expect(useCanvasStore().cells.map(c => c.id)).toEqual(['a1', 'server-2'])
    expect(api.put).not.toHaveBeenCalled()
  })

  it('takes the cell it missed from the server after lost events', async () => {
    get.mockResolvedValue({ ...reply, cells: [] })
    subscribe.mockClear()
    await open()
    get.mockResolvedValue({ ...reply, cells: [{ ...cell, owner: 'agent', content: 'missed' }] })

    const onResync = (subscribe.mock.calls[0] as unknown[])[2] as () => void
    onResync()
    await flushPromises()

    expect(useCanvasStore().cells.map(c => c.content)).toEqual(['missed'])
  })

  it('reads again once loaded when events were lost during the load', async () => {
    let answerLoad: (value: unknown) => void = () => undefined
    get.mockImplementationOnce(() => new Promise(resolve => { answerLoad = resolve }))
    get.mockResolvedValue({ ...reply, cells: [{ ...cell, owner: 'agent', content: 'missed' }] })
    subscribe.mockClear()
    await open()

    const onResync = (subscribe.mock.calls[0] as unknown[])[2] as () => void
    onResync()
    await flushPromises()
    answerLoad({ ...reply, cells: [] })
    await flushPromises()

    expect(get).toHaveBeenCalledTimes(2)
    expect(useCanvasStore().cells.map(c => c.content)).toEqual(['missed'])
  })
})
