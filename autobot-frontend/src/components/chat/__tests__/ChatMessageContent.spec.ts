// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// ChatMessageContent (#18243, step 5a batch 2): the branch order and the regular body the stream had inline.
import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import lv from '@/i18n/locales/lv.json'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/utils/chatMessageFormat', () => ({ formatChatMessageHtml: (c: string) => '<p>' + c + '</p>' }))
// Marks what passed the sanitiser, so a spec can prove the v-html sink sanitises (#19118).
vi.mock('@/utils/sanitize', () => ({ sanitizeChatHtml: (h: string) => '<span data-sanitised>' + h + '</span>' }))

import ChatMessageContent from '../ChatMessageContent.vue'
import { getMessageTypeBadge, getMessageWrapperClass, getSenderIcon, messageTypeOf } from '@/composables/chat/useChatMessageView'
import type { ChatMessage } from '@/stores/useChatStore'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })
const msg = (over: Record<string, unknown> = {}) =>
  ({ id: 'm1', sender: 'assistant', content: 'hello', timestamp: 't', ...over }) as unknown as ChatMessage
const stub = (name: string) => ({ name, template: '<div class="' + name + '"/>' })
const stubs = {
  OverseerPlanMessage: stub('plan'), OverseerStepMessage: stub('step'), StallQuestionCard: stub('question'),
  ImageCell: stub('image'), VideoCell: stub('video'), ChatMessageApproval: stub('approval'),
  CitationsDisplay: { template: '<button class="cites" @click="$emit(\'citation-click\', { step_id: \'s1\' })"/>' },
  MessageAttachments: stub('attachments'),
}
const render = (message: ChatMessage, props: Record<string, unknown> = {}) =>
  mount(ChatMessageContent, { props: { message, ...props }, global: { plugins: [i18n], stubs } })

describe('ChatMessageContent', () => {
  it.each([
    [{ type: 'overseer_plan', metadata: { plan: {} } }, '.plan'],
    [{ type: 'human_question' }, '.question'],
    [{ type: 'overseer_step', metadata: { step: {} } }, '.step'],
    [{ type: 'image', metadata: { image_payload: {} } }, '.image'],
    [{ metadata: { display_type: 'video', video_payload: {} } }, '.video'],
  ])('renders the typed branch %j', (over, selector) => {
    expect(render(msg(over)).find(selector).exists()).toBe(true)
  })

  it('falls through to the text body when a typed message has no payload', () => {
    const w = render(msg({ type: 'overseer_plan' }))
    expect(w.find('.plan').exists()).toBe(false)
    expect(w.find('.message-text').html()).toContain('<p>hello</p>')
  })

  it('sanitises the formatted HTML at the v-html sink', () => {
    expect(render(msg()).find('.message-text [data-sanitised]').html()).toContain('<p>hello</p>')
  })

  it('renders the summary branch inside a details element', () => {
    const w = render(msg({ type: 'summary', content: 'the gist' }))
    expect(w.find('details.summary-details .summary-content').html()).toContain('the gist')
  })

  // #23512: scraped page text arrives padded with layout whitespace.
  const padded = (n: number) => Array.from({ length: n }, (_, i) => `result ${i}` + ' '.repeat(25) + '\n\n\n').join('')

  it('renders command_output with its padding collapsed', () => {
    const w = render(msg({ type: 'command_output', content: padded(3) }))
    const text = w.find('.message-text').html()
    expect(text).not.toMatch(/ {8,}/)
    expect(text).not.toMatch(/\n{3,}/)
    expect(text).toContain('result 0\n\nresult 1')
    expect(w.find('details').exists()).toBe(false)
  })

  it('puts long command_output inside a details element', () => {
    const w = render(msg({ type: 'command_output', content: padded(71) }))
    const body = w.find('details.summary-details .summary-content')
    expect(body.exists()).toBe(true)
    expect(body.html()).not.toMatch(/ {8,}/)
    expect(w.find('summary').text()).toContain('characters')
  })

  it('compacts a streamed tool output, stored as response with its backend type in metadata', () => {
    const w = render(msg({ type: 'response', metadata: { source_type: 'command_output' }, content: padded(71) }))
    expect(w.find('details.summary-details .summary-content').exists()).toBe(true)
  })

  it('leaves other assistant messages untouched', () => {
    const content = 'a' + ' '.repeat(30) + 'b'
    expect(render(msg({ content })).find('.message-text').html()).toContain(content)
  })

  it('shows the streaming dots only for the last assistant message while typing', () => {
    expect(render(msg(), { isTyping: true, isLast: true }).find('.typing-dots').exists()).toBe(true)
    expect(render(msg(), { isTyping: true, isLast: false }).find('.typing-dots').exists()).toBe(false)
    expect(render(msg({ sender: 'user' }), { isTyping: true, isLast: true }).find('.typing-dots').exists()).toBe(false)
  })

  it('shows the metadata line only for an assistant message with showJson on', () => {
    const message = msg({ metadata: { tokens: 12, duration: 340 } })
    expect(render(message).find('.message-metadata').exists()).toBe(false)
    const text = render(message, { showJson: true }).get('.message-metadata').text()
    expect(text).toContain('340ms')
    expect(render(msg({ sender: 'user', metadata: { tokens: 1 } }), { showJson: true }).find('.message-metadata').exists()).toBe(false)
  })

  it('renders the approval block and attachments inside the text body', () => {
    const w = render(msg({ attachments: [{ id: 'a', name: 'f.txt', type: 'text/plain', size: 1, url: '' }] }))
    expect(w.find('.approval').exists()).toBe(true)
    expect(w.find('.attachments').exists()).toBe(true)
  })
})

// #24536: a turn no model answered shows passages from the knowledge base, and must not look like a model's answer.
describe('a knowledge lookup', () => {
  const LEAD = 'The sentence the backend wrote.'
  const PASSAGES = '**1. docs/redis.md**\n\nRedis listens on its default port.'
  const lookup = (content: string, type: string) =>
    msg({ type, content, metadata: { message_type: 'knowledge_lookup', citations: [] } })
  const renderIn = (locale: 'en' | 'lv', message: ChatMessage) => {
    const plugin = createI18n({ legacy: false, locale, messages: { en, lv }, missingWarn: false, fallbackWarn: false })
    return mount(ChatMessageContent, { props: { message }, global: { plugins: [plugin], stubs } }).get('.message-text').text()
  }

  // What the page holds: `response` while the turn is streamed, `message` after the chat is loaded again.
  it.each(['response', 'message'])('is labelled as a lookup when it is held as %s', (type) => {
    const message = lookup(`${LEAD}\n\n${PASSAGES}`, type)
    expect(getMessageTypeBadge(message, i18n.global.t)).toEqual({
      label: en.chat.messages.badgeKnowledgeLookup, icon: 'book', type: 'knowledge_lookup',
    })
    expect(getSenderIcon('assistant', messageTypeOf(message))).toBe('book')
    expect(getMessageWrapperClass(message)).toBe('message assistant-message')
  })

  it.each([['en', en], ['lv', lv]] as const)('says in the language %s that no model is available', (locale, texts) => {
    const found = renderIn(locale, lookup(`${LEAD}\n\n${PASSAGES}`, 'response'))
    expect(found).toContain(texts.chat.knowledgeLookup.found)
    expect(found).toContain('Redis listens on its default port.')
    expect(found).not.toContain(LEAD)

    const nothing = renderIn(locale, lookup(LEAD, 'response'))
    expect(nothing).toContain(texts.chat.knowledgeLookup.nothingFound)
    expect(nothing).not.toContain(LEAD)
  })

  it.each([['en', en], ['lv', lv]] as const)('says in the language %s that part of the search failed', (locale, texts) => {
    const partial = 'The failure sentence the backend wrote.'
    const message = lookup(`${LEAD}\n\n${partial}\n\n${PASSAGES}`, 'response')
    message.metadata = { ...message.metadata, degraded: true }

    const shown = renderIn(locale, message)

    expect(shown).toContain(texts.chat.knowledgeLookup.found)
    expect(shown).toContain(texts.chat.knowledgeLookup.partial)
    expect(shown).toContain('Redis listens on its default port.')
    expect(shown).not.toContain(partial)
  })

  it('leaves the text and the label of a model answer alone', () => {
    const answer = msg({ type: 'response', content: `${LEAD}\n\n${PASSAGES}`, metadata: { message_type: 'llm_response' } })
    expect(renderIn('en', answer)).toContain(LEAD)
    expect(getMessageTypeBadge(answer, i18n.global.t)).toBeNull()
  })
})
