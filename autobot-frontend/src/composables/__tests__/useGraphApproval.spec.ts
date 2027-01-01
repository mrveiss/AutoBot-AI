// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * An approval card raised by the chat graph's interrupt answers through POST /chats/{id}/resume (#20195).
 *
 * The terminal approve route cannot reach a paused graph, so a card whose metadata names `calls` must post its
 * decision to resume and hand the SSE reply to the chat controller's stream consumer. A terminal card keeps the
 * terminal route, unchanged.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

type Card = { id: string; metadata: Record<string, unknown> }

const fetchWithAuth = vi.fn()
const handleStreamingResponse = vi.fn()
const loadChatMessages = vi.fn()
const fakeStore = {
  currentSessionId: 'chat-1',
  currentMessages: [] as Card[],
  updateMessageMetadata: vi.fn((id: string, updates: Record<string, unknown>) => {
    const card = fakeStore.currentMessages.find((m) => m.id === id)
    if (card) Object.assign(card.metadata, updates)
    return !!card
  }),
  isPendingApproval: vi.fn(() => true),
  setPendingApproval: vi.fn(),
  setTyping: vi.fn(),
}

vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: (...args: unknown[]) => fetchWithAuth(...args) }))
vi.mock('@/models/controllers', () => ({
  useChatController: () => ({
    handleStreamingResponse,
    loadChatMessages,
    withActiveStream: (_id: string, run: () => Promise<unknown>) => run(),
  }),
}))
vi.mock('@/utils/debugUtils', () => ({ createLogger: () => ({ error: vi.fn(), warn: vi.fn(), debug: vi.fn() }) }))
const showToast = vi.fn()
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast }) }))
vi.mock('@/i18n', () => ({ default: { global: { t: (key: string) => key } } }))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => fakeStore }))

import {
  isGraphApproval,
  ResumeRejectedError,
  ResumeStreamError,
  useApprovalRouting,
  useStallAnswer,
} from '@/composables/useGraphApproval'

function seedCard(metadata: Record<string, unknown>) {
  const card = { id: 'm1', metadata: { terminal_session_id: 'term-1', requires_approval: true, ...metadata } }
  fakeStore.currentMessages = [card]
  return { store: fakeStore, id: card.id }
}

describe('graph-interrupt approval cards', () => {
  beforeEach(() => {
    fakeStore.currentMessages = []
    fakeStore.updateMessageMetadata.mockClear()
    fakeStore.setPendingApproval.mockClear()
    fetchWithAuth.mockReset()
    handleStreamingResponse.mockReset()
    fetchWithAuth.mockResolvedValue({ ok: true })
  })

  it('tells a graph card from a terminal card by the calls it names', () => {
    expect(isGraphApproval({ calls: [{ tool: 'crm' }] })).toBe(true)
    expect(isGraphApproval({ command: 'ls' })).toBe(false)
    expect(isGraphApproval(undefined)).toBe(false)
  })

  it('posts the decision to /chats/{id}/resume and feeds the reply to the controller', async () => {
    const { store, id } = seedCard({ session_id: 'chat-1', calls: [{ tool: 'crm' }] })
    const terminal = vi.fn()
    const approve = useApprovalRouting(terminal)

    await approve('term-1', true)

    expect(fetchWithAuth).toHaveBeenCalledTimes(1)
    const [url, init] = fetchWithAuth.mock.calls[0]
    expect(url).toMatch(/\/chats\/chat-1\/resume$/)
    expect(init.method).toBe('POST')
    expect(JSON.parse(init.body)).toEqual({ approved: true, reason: '' })
    expect(handleStreamingResponse).toHaveBeenCalledWith({ ok: true }, 'chat-1', true)
    expect(terminal).not.toHaveBeenCalled()
    expect(store.currentMessages.find((m) => m.id === id)?.metadata?.approval_status).toBe('approved')
  })

  it('a held non-command tool (click) is approved and refused through resume, never the terminal route (#19957)', async () => {
    const calls = [{ tool: 'click', params: { selector: '#buy' } }]
    const terminal = vi.fn()
    const approve = useApprovalRouting(terminal)

    seedCard({ session_id: 'chat-1', command: 'click {"selector": "#buy"}', calls })
    expect(isGraphApproval(fakeStore.currentMessages[0].metadata)).toBe(true)
    await approve('term-1', true)
    expect(JSON.parse(fetchWithAuth.mock.calls[0][1].body)).toEqual({ approved: true, reason: '' })

    seedCard({ session_id: 'chat-1', calls })
    await approve('term-1', false, 'not now')
    expect(JSON.parse(fetchWithAuth.mock.calls[1][1].body)).toEqual({ approved: false, reason: 'not now' })
    expect(terminal).not.toHaveBeenCalled()
  })

  it('posts a denial with approved=false', async () => {
    seedCard({ session_id: 'chat-1', calls: [{ tool: 'crm' }] })
    await useApprovalRouting(vi.fn())('term-1', false)
    expect(JSON.parse(fetchWithAuth.mock.calls[0][1].body).approved).toBe(false)
  })

  it('leaves a terminal card on the terminal route', async () => {
    seedCard({ command: 'ls', command_id: 'c1' })
    const terminal = vi.fn()
    await useApprovalRouting(terminal)('term-1', true, undefined, 'c1', { command: 'ls', risk_level: 'low' })
    expect(fetchWithAuth).not.toHaveBeenCalled()
    expect(terminal).toHaveBeenCalledTimes(1)
    expect(terminal.mock.calls[0][0]).toBe('term-1')
  })

  it('does not feed the controller when resume is refused', async () => {
    seedCard({ session_id: 'chat-1', calls: [{ tool: 'crm' }] })
    fetchWithAuth.mockResolvedValue({ ok: false, status: 403 })
    await expect(useApprovalRouting(vi.fn())('term-1', true)).rejects.toThrow()
    expect(handleStreamingResponse).not.toHaveBeenCalled()
  })

  it('gives the approval controls back when the resume is refused (#21022)', async () => {
    const { store, id } = seedCard({ session_id: 'chat-1', calls: [{ tool: 'crm' }], approval_status: 'pending' })
    fetchWithAuth.mockResolvedValue({ ok: false, status: 400 })
    await expect(useApprovalRouting(vi.fn())('term-1', true, 'go')).rejects.toBeInstanceOf(ResumeRejectedError)
    expect(store.currentMessages.find((m) => m.id === id)?.metadata?.approval_status).toBe('pending')
    expect(store.setPendingApproval.mock.calls).toEqual([[false, 'chat-1'], [true, 'chat-1']])
  })

  it('a 409 (nothing to resume) is shown as already handled, not as an error (#21939)', async () => {
    const { store, id } = seedCard({ session_id: 'chat-1', calls: [{ tool: 'crm' }], approval_status: 'pending' })
    showToast.mockClear()
    fetchWithAuth.mockResolvedValue({ ok: false, status: 409, json: async () => ({ detail: { code: 'nothing_to_resume' } }) })
    await expect(useApprovalRouting(vi.fn())('term-1', true, 'go')).resolves.toBeUndefined()
    expect(store.currentMessages.find((m) => m.id === id)?.metadata?.approval_status).toBe('handled')
    expect(showToast).toHaveBeenCalledWith('chat.interface.approvalAlreadyHandled', 'info', 3000)
    expect(store.setPendingApproval.mock.calls).toEqual([[false, 'chat-1']])
  })
})

describe('an answer names the card it answers', () => {
  beforeEach(() => {
    showToast.mockClear()
    fakeStore.setPendingApproval.mockClear()
    fetchWithAuth.mockReset()
    fetchWithAuth.mockResolvedValue({ ok: true })
  })

  const card = (id: string, cardId: string) => ({
    id,
    metadata: {
      terminal_session_id: 'term-1',
      session_id: 'chat-1',
      requires_approval: true,
      calls: [{ tool: 'crm' }],
      card_id: cardId,
    } as Record<string, unknown>,
  })

  it('sends the card id of the message whose button was pressed, not of an older card', async () => {
    fakeStore.currentMessages = [card('m1', 'approval-old'), card('m2', 'approval-new')]
    await useApprovalRouting(vi.fn())('term-1', true, undefined, undefined, undefined, 'm2')
    expect(JSON.parse(fetchWithAuth.mock.calls[0][1].body)).toEqual({ approved: true, reason: '', card_id: 'approval-new' })
    expect(fakeStore.currentMessages[0].metadata.approval_status).toBeUndefined()
  })

  it('answers a terminal card next to an older graph card on its own route', async () => {
    const terminalCard = { id: 'm2', metadata: { terminal_session_id: 'term-1', requires_approval: true } as Record<string, unknown> }
    fakeStore.currentMessages = [card('m1', 'approval-old'), terminalCard]
    const terminal = vi.fn()
    await useApprovalRouting(terminal)('term-1', true, undefined, 'c2', undefined, 'm2')
    expect(fetchWithAuth).not.toHaveBeenCalled()
    expect(terminal.mock.calls[0][3]).toBe('c2')
    terminal.mock.calls[0][4]('term-1', 'approved')
    expect(terminalCard.metadata.approval_status).toBe('approved')
    expect(fakeStore.currentMessages[0].metadata.approval_status).toBeUndefined()
  })

  const notWaiting = {
    ok: false,
    status: 409,
    json: async () => ({ detail: { code: 'not_the_waiting_request' } }),
  }

  it('closes a card that is no longer the waiting one and loads the messages, so the waiting one shows', async () => {
    fakeStore.currentMessages = [card('m1', 'approval-old')]
    fetchWithAuth.mockResolvedValue(notWaiting)
    loadChatMessages.mockReset()
    await expect(
      useApprovalRouting(vi.fn())('term-1', true, 'go', undefined, undefined, 'm1')
    ).resolves.toBeUndefined()
    expect(fakeStore.currentMessages[0].metadata.approval_status).toBe('not_waiting')
    expect(fakeStore.currentMessages[0].metadata.approval_comment).toBeUndefined() // nothing was decided
    expect(showToast).toHaveBeenCalledWith('chat.interface.approvalNotWaiting', 'warning', 5000)
    expect(loadChatMessages.mock.calls).toEqual([['chat-1']])
    // A pending flag left on would make the load skip itself.
    expect(fakeStore.setPendingApproval.mock.calls).toEqual([[false, 'chat-1']])
  })

  it('does not load the messages of a chat the person has left', async () => {
    fakeStore.currentMessages = [card('m1', 'approval-old')]
    fakeStore.currentSessionId = 'chat-2'
    fetchWithAuth.mockResolvedValue(notWaiting)
    loadChatMessages.mockReset()
    await useApprovalRouting(vi.fn())('term-1', true, undefined, undefined, undefined, 'm1')
    fakeStore.currentSessionId = 'chat-1'
    expect(fakeStore.currentMessages[0].metadata.approval_status).toBe('not_waiting')
    expect(loadChatMessages).not.toHaveBeenCalled()
  })
})

describe('other 409s of the resume route are not "already handled" (#21939)', () => {
  it('restores the card and rejects when the 409 is not the nothing-to-resume code', async () => {
    const { store, id } = seedCard({ session_id: 'chat-1', calls: [{ tool: 'crm' }], approval_status: 'pending' })
    showToast.mockClear()
    fetchWithAuth.mockResolvedValue({
      ok: false,
      status: 409,
      json: async () => ({ detail: 'The request does not answer the pending question' }),
    })
    await expect(useApprovalRouting(vi.fn())('term-1', true, 'go')).rejects.toBeInstanceOf(ResumeRejectedError)
    expect(store.currentMessages.find((m) => m.id === id)?.metadata?.approval_status).toBe('pending')
    expect(showToast).not.toHaveBeenCalled()
  })
})

describe('an unreadable refusal body (#21939)', () => {
  it('keeps the status and the parse failure as cause, and restores the card', async () => {
    const { store, id } = seedCard({ session_id: 'chat-1', calls: [{ tool: 'crm' }], approval_status: 'pending' })
    const parseFailure = new SyntaxError('Unexpected end of JSON input')
    fetchWithAuth.mockResolvedValue({ ok: false, status: 409, json: async () => Promise.reject(parseFailure) })
    const failure = await useApprovalRouting(vi.fn())('term-1', true, 'go').catch((e: unknown) => e)
    expect(failure).toBeInstanceOf(ResumeRejectedError)
    expect(failure).toMatchObject({ status: 409, code: undefined })
    expect((failure as Error).cause).toBe(parseFailure)
    expect(store.currentMessages.find((m) => m.id === id)?.metadata?.approval_status).toBe('pending')
  })
})

describe('stall question answers (#21022)', () => {
  const card = () => ({ id: 'q-card', metadata: { session_id: 'chat-1', question_id: 'q1' } })
  const answered = () => fakeStore.currentMessages[0].metadata.answered

  beforeEach(() => {
    fakeStore.currentMessages = [card()]
    fetchWithAuth.mockReset()
    handleStreamingResponse.mockReset()
    fetchWithAuth.mockResolvedValue({ ok: true })
  })

  it('binds the answer to its question and marks the card answered once the stream is clean', async () => {
    handleStreamingResponse.mockResolvedValue(false)
    await useStallAnswer()(fakeStore.currentMessages[0] as never, 'use host B')
    expect(JSON.parse(fetchWithAuth.mock.calls[0][1].body)).toEqual({ answer: 'use host B', question_id: 'q1' })
    expect(answered()).toBe(true)
  })

  it('an HTTP 200 whose stream reports an error leaves the question open and retryable', async () => {
    handleStreamingResponse.mockResolvedValue(true)
    await expect(useStallAnswer()(fakeStore.currentMessages[0] as never, 'use host B')).rejects.toBeInstanceOf(
      ResumeStreamError
    )
    expect(answered()).toBe(false)
  })

  it('a stream read that throws leaves the question open and retryable (#21022)', async () => {
    handleStreamingResponse.mockRejectedValue(new Error('reader failed'))
    await expect(useStallAnswer()(fakeStore.currentMessages[0] as never, 'use host B')).rejects.toThrow('reader failed')
    expect(answered()).toBe(false)
  })

  it('a rejected request carries its status and never marks the card answered', async () => {
    fetchWithAuth.mockResolvedValue({ ok: false, status: 400 })
    const attempt = useStallAnswer()(fakeStore.currentMessages[0] as never, 'bad')
    await expect(attempt).rejects.toMatchObject({ status: 400 })
    await expect(attempt).rejects.toBeInstanceOf(ResumeRejectedError)
    expect(answered()).toBeUndefined()
    expect(handleStreamingResponse).not.toHaveBeenCalled()
  })

  it('control: an empty answer (stop here) is still sent as an explicit answer', async () => {
    handleStreamingResponse.mockResolvedValue(false)
    await useStallAnswer()(fakeStore.currentMessages[0] as never, '')
    expect(JSON.parse(fetchWithAuth.mock.calls[0][1].body)).toEqual({ answer: '', question_id: 'q1' })
  })
})

describe('a card answered after the person opened another chat (#21357)', () => {
  beforeEach(() => {
    fakeStore.currentSessionId = 'chat-2' // the card belongs to chat-1
    fakeStore.updateMessageMetadata.mockClear()
    fakeStore.setPendingApproval.mockClear()
    fetchWithAuth.mockReset()
    handleStreamingResponse.mockReset()
    fetchWithAuth.mockResolvedValue({ ok: true })
    handleStreamingResponse.mockResolvedValue(false)
  })

  afterEach(() => {
    fakeStore.currentSessionId = 'chat-1'
  })

  it('updates the stall card in its own chat', async () => {
    fakeStore.currentMessages = [{ id: 'q-card', metadata: { session_id: 'chat-1', question_id: 'q1' } }]
    await useStallAnswer()(fakeStore.currentMessages[0] as never, 'go')
    expect(fakeStore.updateMessageMetadata).toHaveBeenCalledWith('q-card', { answered: true, answer_text: 'go' }, 'chat-1')
    expect(handleStreamingResponse).toHaveBeenCalledWith({ ok: true }, 'chat-1', true)
  })

  it('sets and restores the pending-approval flag on the card chat, not the open one', async () => {
    seedCard({ session_id: 'chat-1', calls: [{ tool: 'crm' }] })
    await useApprovalRouting(vi.fn())('term-1', true)
    expect(fakeStore.setPendingApproval.mock.calls).toEqual([[false, 'chat-1']])
    fakeStore.setPendingApproval.mockClear()

    seedCard({ session_id: 'chat-1', calls: [{ tool: 'crm' }] })
    handleStreamingResponse.mockRejectedValue(new Error('reader failed'))
    await expect(useApprovalRouting(vi.fn())('term-1', true)).rejects.toThrow('reader failed')
    expect(fakeStore.setPendingApproval.mock.calls).toEqual([[false, 'chat-1'], [true, 'chat-1']])
    expect(fakeStore.updateMessageMetadata).toHaveBeenLastCalledWith('m1', expect.anything(), 'chat-1')
  })
})
