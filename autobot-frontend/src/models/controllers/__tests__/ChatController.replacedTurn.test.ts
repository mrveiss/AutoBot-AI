// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #16805: the server replaces the sender's running turn when the next message arrives; the page sends no cancel.
import { describe, it, expect, beforeAll, beforeEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { invalidateCache: vi.fn(), post } }))
vi.mock('@/models/repositories', async () => {
  const mod = await import('../../repositories/ChatRepository')
  return { chatRepository: new mod.ChatRepository() }
})

import i18n from '@/i18n'
import en from '@/i18n/locales/en.json'
import { ChatController } from '../ChatController'
import { chatRepository } from '@/models/repositories'
import { useChatStore } from '@/stores/useChatStore'

/** A streamed answer the test pushes events into, one at a time. */
function controlledStream() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const body = new ReadableStream<Uint8Array>({ start: (c) => { controller = c } })
  const enc = new TextEncoder()
  return {
    response: { body } as unknown as Response,
    push: (chunk: Record<string, unknown>) => controller.enqueue(enc.encode(`data: ${JSON.stringify(chunk)}\n`)),
    close: () => controller.close(),
    cut: () => controller.error(new Error('connection lost')),
  }
}

const streaming = (s: ReturnType<typeof controlledStream>) => ({ type: 'streaming', response: s.response }) as never
const reply = (id: string, content: string) => ({ type: 'response', id, content, metadata: { message_id: id } })
const CANCELLED = { type: 'cancelled', id: 'c1', content: 'Generation stopped.', metadata: { reason: 'client_cancel' } }

describe('a new message while a reply streams (#16805)', () => {
  let chat: ChatController
  let store: ReturnType<typeof useChatStore>
  let chatId: string

  beforeAll(() => i18n.global.setLocaleMessage('en', en))

  beforeEach(() => {
    vi.restoreAllMocks()
    post.mockReset()
    setActivePinia(createPinia())
    chat = new ChatController()
    store = useChatStore()
    chatId = store.createNewSession('A')
  })

  const messages = () => store.sessions.find((s) => s.id === chatId)!.messages
  const shown = () => messages().map((m) => [m.sender, m.content, m.status])

  it("keeps a voice turn's language on the page's message, so a save does not lose it (#20113)", async () => {
    const one = controlledStream()
    vi.spyOn(chatRepository, 'sendMessage').mockResolvedValueOnce(streaming(one))

    const sending = chat.sendMessage('one', { turn_language: 'lv', turn_language_source: 'spoken' })
    one.push(reply('r1', 'viens'))
    one.close()
    await sending

    expect(messages()[0].metadata).toEqual({ turn_language: 'lv', turn_language_source: 'spoken' })
  })

  it('posts both without a cancel call, keeps them in order, and only the second gets a reply', async () => {
    const [one, two] = [controlledStream(), controlledStream()]
    const send = vi.spyOn(chatRepository, 'sendMessage')
      .mockResolvedValueOnce(streaming(one))
      .mockResolvedValueOnce(streaming(two))

    const first = chat.sendMessage('one')
    await vi.waitFor(() => expect(messages()[0]?.status).toBe('sent'))
    const second = chat.sendMessage('two')
    await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2))
    one.push(CANCELLED) // the server replaced the first turn before it said anything
    one.close()
    two.push(reply('r2', 'answer to two'))
    two.close()
    await Promise.all([first, second])

    expect(post).not.toHaveBeenCalled()
    expect(shown()).toEqual([
      ['user', 'one', 'sent'],
      ['user', 'two', 'sent'],
      ['assistant', 'answer to two', 'sent'],
    ])
  })

  it('keeps what had arrived of the replaced reply, also when its stream is cut', async () => {
    const [one, two] = [controlledStream(), controlledStream()]
    const send = vi.spyOn(chatRepository, 'sendMessage')
      .mockResolvedValueOnce(streaming(one))
      .mockResolvedValueOnce(streaming(two))

    const first = chat.sendMessage('one')
    one.push(reply('r1', 'half an ans'))
    await vi.waitFor(() => expect(messages()[1]?.content).toBe('half an ans'))
    const second = chat.sendMessage('two')
    await vi.waitFor(() => expect(messages()[2]?.status).toBe('sent'))
    one.cut()
    await first
    two.close()
    await second

    expect(send).toHaveBeenCalledTimes(2) // no retry: it would replace the newer turn
    expect(shown()).toEqual([
      ['user', 'one', 'sent'],
      ['assistant', 'half an ans', 'sent'],
      ['user', 'two', 'sent'],
    ])
  })

  it('does not retry a replaced message the server never answered, and adds no failure notice', async () => {
    let fail!: (e: Error) => void
    const two = controlledStream()
    const send = vi.spyOn(chatRepository, 'sendMessage')
      .mockImplementationOnce(() => new Promise<never>((_, reject) => { fail = reject }))
      .mockResolvedValueOnce(streaming(two))

    const first = chat.sendMessage('one')
    await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(1))
    const second = chat.sendMessage('two')
    await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2))
    fail(new Error('offline'))
    await expect(first).resolves.toBeTruthy()
    two.close()
    await second

    expect(send).toHaveBeenCalledTimes(2)
    expect(shown()).toEqual([['user', 'one', 'error'], ['user', 'two', 'sent']]) // it never arrived: say so
  })

  it('shows the busy answer and leaves the message marked as sent', async () => {
    const one = controlledStream()
    vi.spyOn(chatRepository, 'sendMessage').mockResolvedValueOnce(streaming(one))
    const busy = 'This message was not worked on: an earlier action in this chat is still running.'

    const sent = chat.sendMessage('one')
    one.push({ type: 'error', id: 'e1', content: busy, metadata: {} })
    one.close()
    await sent

    expect(shown()).toEqual([['user', 'one', 'sent'], ['assistant', `Error: ${busy}`, 'error']])
  })

  it('a still-running line is its own entry, which a later error does not overwrite', async () => {
    const one = controlledStream()

    const done = chat.handleStreamingResponse(one.response, chatId)
    one.push({ type: 'system', id: 's1', content: 'An action that had begun is still running.', metadata: {} })
    one.push({ type: 'error', id: 'e1', content: 'An unexpected error occurred.', metadata: {} })
    one.close()
    await done

    expect(messages().map((m) => m.content)).toEqual([
      'An action that had begun is still running.',
      'Error: An unexpected error occurred.',
    ])
  })

  it('reports an error for a decision stopped before it was applied, though `cancelled` follows', async () => {
    const one = controlledStream()

    const done = chat.handleStreamingResponse(one.response, chatId)
    one.push({ type: 'error', id: 'e1', content: 'Your decision was not applied.', metadata: {} })
    one.push(CANCELLED)
    one.close()

    await expect(done).resolves.toBe(true) // useGraphApproval offers the decision again on true
  })

  it('a later message the server rejects replaces nothing, also when the reply is cut before it is rejected', async () => {
    Object.assign(chat, { retryAttempts: 1 })
    const one = controlledStream()
    let reject!: (e: Error) => void
    const send = vi.spyOn(chatRepository, 'sendMessage')
      .mockResolvedValueOnce(streaming(one))
      .mockImplementationOnce(() => new Promise<never>((_, no) => { reject = no }))

    const first = chat.sendMessage('one')
    const firstFails = expect(first).rejects.toThrow()
    one.push(reply('r1', 'half an ans'))
    await vi.waitFor(() => expect(messages()[1]?.content).toBe('half an ans'))
    const second = chat.sendMessage('two')
    const secondFails = expect(second).rejects.toThrow()
    await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2))
    one.cut()
    reject(new Error('offline'))
    await Promise.all([firstFails, secondFails])

    expect(messages()[1]).toMatchObject({ content: 'Response was interrupted due to an error.', status: 'error' })
  })

  it('shows the busy answer and the still-running line in the page\'s language, by their keys', async () => {
    const one = controlledStream()

    const done = chat.handleStreamingResponse(one.response, chatId)
    one.push({ type: 'system', id: 's1', content: 'server text', metadata: { i18n_key: 'chat.turn.stillRunning' } })
    one.push({ type: 'error', id: 'e1', content: 'server text', metadata: { i18n_key: 'chat.turn.busy' } })
    one.push({ type: 'system', id: 's2', content: 'a newer server\'s text', metadata: { i18n_key: 'chat.turn.unknown' } })
    one.close()
    await done

    expect(messages().map((m) => m.content)).toEqual([en.chat.turn.stillRunning, en.chat.turn.busy, "a newer server's text"])
  })
})
