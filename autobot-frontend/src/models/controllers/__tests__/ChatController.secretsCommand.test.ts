// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #24482: the browser's copy of a /secrets message is never the typed text, and ends as the server's history text.
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { setActivePinia, createPinia } from 'pinia'

const m = vi.hoisted(() => ({ sendMessage: vi.fn(), saveChatMessages: vi.fn() }))

vi.mock('@/utils/ApiClient', () => ({ default: { invalidateCache: vi.fn() } }))
vi.mock('@/composables/useRequestQueue', () => ({
  requestQueue: { enqueue: vi.fn(({ fn }: { fn: () => unknown }) => fn()) }
}))
vi.mock('@/models/repositories', () => ({ chatRepository: m }))

import { ChatController } from '../ChatController'
import { useChatStore } from '@/stores/useChatStore'
import { COMMAND_WORDS, SECRETS_PLACEHOLDER, isChatCommand, isSecretsCommand, shownText } from '@/utils/chatCommand'

const BACKEND = resolve(dirname(fileURLToPath(import.meta.url)), '../../../../../autobot-backend')
const backendFile = (name: string) => readFileSync(resolve(BACKEND, name), 'utf-8')
// the table the server's test runs too
const CASES: { text: string; secrets: boolean; known: boolean }[] = JSON.parse(backendFile('chat_command_cases_24482.json'))
const VALUE = 'x'.repeat(16)
const TYPED = `/secrets add db password ${VALUE}`
const KEPT = '/secrets add db password **********'
const answer = { type: 'response', content: 'done', metadata: { message_id: 'r1', user_message_text: KEPT } }

function streamed(): { type: string; response: Response } {
  const bytes = new TextEncoder().encode(`data: ${JSON.stringify(answer)}\n`)
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      c.enqueue(bytes)
      c.close()
    }
  })
  return { type: 'streaming', response: { body } as unknown as Response }
}

describe('a /secrets message in the browser (#24482)', () => {
  let chat: ChatController
  let store: ReturnType<typeof useChatStore>
  const userTexts = () => store.currentSession!.messages.filter((x) => x.sender === 'user').map((x) => x.content)

  beforeEach(() => {
    setActivePinia(createPinia())
    m.sendMessage.mockReset()
    m.saveChatMessages.mockReset()
    chat = new ChatController()
    store = useChatStore()
    store.createNewSession('A')
  })

  it('is held masked until the answer, then takes the text the server kept', async () => {
    let held: string[] = []
    m.sendMessage.mockImplementation(async () => {
      held = userTexts()
      return streamed()
    })
    await chat.sendMessage(TYPED)
    expect(m.sendMessage.mock.calls[0][0]).toBe(TYPED) // the server gets the value
    expect(held).toEqual([SECRETS_PLACEHOLDER])
    expect(userTexts()).toEqual([KEPT])
    await chat.saveChatSession()
    expect(JSON.stringify(m.saveChatMessages.mock.calls)).not.toContain(VALUE)
  })

  it("is one message when the server's live copy arrives before the answer", async () => {
    m.sendMessage.mockImplementation(async () => {
      const sessionId = store.currentSessionId!
      store.applyRemoteMessage(sessionId, { id: 'srv-1', sender: 'user', content: KEPT, timestamp: new Date() })
      return streamed()
    })
    await chat.sendMessage(TYPED)
    expect(userTexts()).toEqual([KEPT])
  })

  it('stays masked when the send fails', async () => {
    chat = new ChatController()
    Object.assign(chat, { retryAttempts: 1 })
    m.sendMessage.mockRejectedValue(new Error('offline'))
    await expect(chat.sendMessage(TYPED)).rejects.toThrow()
    expect(userTexts()).toEqual([SECRETS_PLACEHOLDER])
  })

  it('updates only the message of this send', async () => {
    const other = store.addMessage({ content: SECRETS_PLACEHOLDER, sender: 'user', status: 'error' }, store.currentSessionId!)
    m.sendMessage.mockImplementation(async () => streamed())
    await chat.sendMessage(TYPED)
    expect(userTexts()).toEqual([SECRETS_PLACEHOLDER, KEPT])
    expect(store.currentSession!.messages.find((x) => x.id === other)!.content).toBe(SECRETS_PLACEHOLDER)
  })

  it.each(CASES)('reads $text as the server does', ({ text, secrets, known }) => {
    expect([isSecretsCommand(text), isChatCommand(text)]).toEqual([secrets, known])
  })

  it('shows an ordinary message as typed', () => {
    expect(shownText('about my secrets')).toBe('about my secrets')
  })

  it("knows the same command words as the server's parse_command", () => {
    const handler = backendFile('slash_command_handler.py')
    const words = [...handler.matchAll(/^\s+"(\w+)": CommandType\.\w+,$/gm)].map((found) => found[1])
    expect([...COMMAND_WORDS].sort()).toEqual(words.sort())
  })
})
