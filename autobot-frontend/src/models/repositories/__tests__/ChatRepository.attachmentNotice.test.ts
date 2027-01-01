// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * #21006: a reloaded chat renders a stored attachment notice through the same `chat.attachmentNotice.<code>`
 * path as the live stream, so a refreshed page still explains a dropped file.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

const fetchWithAuth = vi.fn()
vi.mock('@/utils/fetchWithAuth', () => ({
  fetchWithAuth: (...args: unknown[]) => fetchWithAuth(...args),
}))
vi.mock('@/config/ssot-config', () => ({
  getApiBase: () => '/api',
  getBackendUrl: () => 'http://backend',
}))
vi.mock('@/utils/ApiClient', () => ({ default: { call: vi.fn() } }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: vi.fn(() => 300000) } }))
vi.mock('@/i18n', () => ({
  default: {
    global: {
      t: (key: string, params?: Record<string, unknown>) =>
        `${key}|${params?.filename}|${params?.limit}`,
    },
  },
}))
vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  useToast: () => ({ showToast: vi.fn() }),
}))

import { ChatRepository } from '../ChatRepository'
import { attachmentNoticeText } from '@/utils/attachmentNotice'

const stored = {
  id: 'n1',
  sender: 'system',
  text: 'English fallback stored by the backend',
  messageType: 'attachment_notice',
  metadata: { code: 'truncated', filename: 'big.txt' },
  timestamp: '2026-11-09 10:00:00',
}

describe('ChatRepository.getChatMessages stored attachment notices (#21006)', () => {
  beforeEach(() => {
    fetchWithAuth.mockReset()
    fetchWithAuth.mockResolvedValue({
      ok: true,
      headers: { get: () => 'application/json' },
      json: async () => ({ data: { messages: [stored] } }),
    })
  })

  it('renders the same text as the live notice, not the stored fallback', async () => {
    const [message] = await new ChatRepository().getChatMessages('chat-1')
    expect(message.content).toBe(attachmentNoticeText({ code: 'truncated', filename: 'big.txt' }))
    expect(message.content).toBe('chat.attachmentNotice.truncated_legacy|big.txt|')
  })

  it('leaves an ordinary stored message text alone', async () => {
    fetchWithAuth.mockResolvedValue({
      ok: true,
      headers: { get: () => 'application/json' },
      json: async () => ({
        data: { messages: [{ ...stored, messageType: 'response', text: 'hello' }] },
      }),
    })
    const [message] = await new ChatRepository().getChatMessages('chat-1')
    expect(message.content).toBe('hello')
  })
})

describe('ChatRepository.getChatMessages stored identifier (#23911)', () => {
  it('sets message_id from the stored id only, never from the fallback id', async () => {
    fetchWithAuth.mockResolvedValue({
      ok: true,
      headers: { get: () => 'application/json' },
      json: async () => ({ data: { messages: [stored, { ...stored, id: undefined }] } }),
    })
    const [kept, unnamed] = await new ChatRepository().getChatMessages('chat-1')
    expect(kept.message_id).toBe('n1')
    expect(unnamed.id).toBeTruthy()
    expect(unnamed.message_id).toBeUndefined()
  })
})

describe('ChatRepository.saveChatMessages and the page summary (#23911)', () => {
  it('sends every message but the summary', async () => {
    fetchWithAuth.mockReset()
    fetchWithAuth.mockResolvedValue({
      ok: true,
      headers: { get: () => 'application/json' },
      json: async () => ({ success: true }),
    })
    const real = { id: 'u1', sender: 'user' as const, content: 'hello', timestamp: '2026-12-26T10:00:00Z' }
    const summary = { ...real, id: 'summary_1', sender: 'system' as const, metadata: { is_summary: true } }
    await new ChatRepository().saveChatMessages({ chatId: 'chat-1', messages: [summary, real, { ...real, id: 'u2' }] })
    const [, init] = fetchWithAuth.mock.calls[0] as [string, { body: string }]
    expect(JSON.parse(init.body).data.messages.map((m: { id: string }) => m.id)).toEqual(['u1', 'u2'])
  })
})

describe('ChatRepository notice messages across load and save (#17820)', () => {
  const reply = (body: unknown) => ({
    ok: true,
    headers: { get: () => 'application/json' },
    json: async () => body,
  })

  it.each(['content_notice', 'attachment_notice', 'response'])('keeps the type and id of a stored %s', async (type) => {
    fetchWithAuth.mockReset()
    fetchWithAuth.mockResolvedValueOnce(reply({ data: { messages: [{ ...stored, messageType: type }] } }))
    fetchWithAuth.mockResolvedValueOnce(reply({ success: true }))
    const repository = new ChatRepository()
    const loaded = await repository.getChatMessages('chat-1')
    await repository.saveChatMessages({ chatId: 'chat-1', messages: loaded })
    const [, init] = fetchWithAuth.mock.calls[1] as [string, { body: string }]
    expect(JSON.parse(init.body).data.messages[0]).toMatchObject({ id: 'n1', type })
  })
})
