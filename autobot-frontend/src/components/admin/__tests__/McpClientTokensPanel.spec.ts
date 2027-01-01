// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #22217: the panel lists the MCP client tokens and makes a new one, whose full text is shown once.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const { get, post, copy, resetCopied } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), copy: vi.fn(), resetCopied: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { get, post } }))
vi.mock('@/composables/useClipboard', () => ({
  useClipboard: () => ({ copy, copied: false, error: null, resetCopied }),
}))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: () => {}, info: () => {}, warn: () => {}, error: () => {} }),
}))

import McpClientTokensPanel from '../McpClientTokensPanel.vue'

const L = en.admin.mcpServers.tokens
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const TOKEN = {
  token_id: 'id-1', label: 'Editor', scopes: ['kb', 'later'], created_at: 1_766_880_000, last_used: null, masked_secret: 'x', mint_again: false,
}
const MADE = { token_id: 'id-2', token: 'full-text:kb', scopes: ['kb'], label: 'New one' }
const listed = (...tokens: unknown[]) => ({ tokens, count: tokens.length })
let wrapper: VueWrapper

async function open() {
  wrapper = mount(McpClientTokensPanel, { global: { plugins: [i18n], stubs: { teleport: true } }, attachTo: document.body })
  await flushPromises()
}
const at = (id: string) => wrapper.find(`[data-testid="${id}"]`)
const submitButton = () => wrapper.get('button[type="submit"]')

async function fillIn() {
  await at('mcp-token-new').trigger('click')
  await wrapper.get('form input[type="text"]').setValue(' New one ')
  await wrapper.get('input[name="kb"]').setValue(true)
}

async function makeOne() {
  await fillIn()
  post.mockResolvedValue(MADE)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
}

describe('McpClientTokensPanel.vue', () => {
  beforeEach(() => {
    get.mockResolvedValue(listed(TOKEN))
  })
  afterEach(() => wrapper.unmount())

  it('lists the tokens, also with a scope that this page does not know', async () => {
    await open()
    expect(get).toHaveBeenCalledWith('/api/mcp/tokens')
    for (const text of ['Editor', 'id-1', L.scope.kb, 'later', '2025', L.never]) expect(wrapper.text()).toContain(text)
  })

  it('marks only a token that names no minter as one to make again (#22437)', async () => {
    get.mockResolvedValue(listed(TOKEN))
    await open()
    expect(at('mcp-token-mint-again').exists()).toBe(false)
    wrapper.unmount()

    get.mockResolvedValue(listed(TOKEN, { ...TOKEN, token_id: 'id-old', scopes: ['code'], mint_again: true }))
    await open()
    expect(wrapper.findAll('[data-testid="mcp-token-mint-again"]')).toHaveLength(1)
    expect(at('mcp-token-mint-again').text()).toBe(L.mintAgain)
  })

  it('says so when there is none', async () => {
    get.mockResolvedValue(listed())
    await open()
    expect(wrapper.text()).toContain(L.empty)
  })

  it('a list that cannot be read is an error, not an empty list', async () => {
    get.mockRejectedValue(new Error('down'))
    await open()
    expect(at('mcp-tokens-failed').text()).toContain(L.loadFailed)
    expect(wrapper.text()).not.toContain(L.empty)
  })

  it('a refresh that fails takes away the notice that there are none', async () => {
    get.mockResolvedValue(listed())
    await open()
    get.mockRejectedValue(new Error('down'))
    await wrapper.findAll('button').find((button) => button.text() === en.common.refresh)?.trigger('click')
    await flushPromises()
    expect(at('mcp-tokens-failed').exists()).toBe(true)
    expect(wrapper.text()).not.toContain(L.empty)
  })

  it('makes no token without a name and a scope', async () => {
    await open()
    await at('mcp-token-new').trigger('click')
    expect(submitButton().attributes('disabled')).toBeDefined()
    await wrapper.get('form input[type="text"]').setValue('New one')
    expect(submitButton().attributes('disabled')).toBeDefined()
    await wrapper.get('input[name="kb"]').setValue(true)
    expect(submitButton().attributes('disabled')).toBeUndefined()
  })

  it('makes a token, lists it, and shows its full text once', async () => {
    await open()
    copy.mockResolvedValue(true)
    get.mockResolvedValue(listed(TOKEN, { ...TOKEN, token_id: 'id-2', label: 'New one' }))
    await makeOne()

    expect(post).toHaveBeenCalledWith('/api/mcp/tokens', { label: 'New one', scopes: ['kb'] })
    expect(at('mcp-token-created').get('input').element.value).toBe(MADE.token)
    expect(wrapper.text()).toContain('id-2')
    await at('mcp-token-copy').trigger('click')
    expect(copy).toHaveBeenCalledWith(MADE.token)

    await at('mcp-token-done').trigger('click')
    await at('mcp-token-new').trigger('click')
    expect(at('mcp-token-created').exists()).toBe(false)
    expect(wrapper.html()).not.toContain(MADE.token)
  })

  it('keeps what was filled in when the token could not be made', async () => {
    await open()
    await fillIn()
    post.mockRejectedValue(new Error('down'))
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(at('mcp-token-create-failed').text()).toContain(L.createFailed)
    const name = wrapper.get<HTMLInputElement>('form input[type="text"]').element
    expect(name.value).toBe(' New one ')
    expect(document.activeElement).toBe(name)
    expect(submitButton().attributes('disabled')).toBeUndefined()
    expect(get).toHaveBeenCalledTimes(2) // the token may exist although its answer was lost
  })

  it('sends one request however often the form is submitted', async () => {
    await open()
    await fillIn()
    post.mockReturnValue(new Promise(() => {}))
    await wrapper.get('form').trigger('submit')
    expect(submitButton().attributes('disabled')).toBeDefined()
    // what the token gets was sent already, so it can't be changed any more
    expect(wrapper.findAll('form input').every((input) => input.attributes('disabled') !== undefined)).toBe(true)
    await wrapper.get('form').trigger('submit')
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('moves the focus to the new token, and Escape does not throw it away', async () => {
    await open()
    await makeOne()
    const field = at('mcp-token-created').get('input')
    expect(document.activeElement).toBe(field.element)
    await field.trigger('keydown', { key: 'Escape' })
    expect(at('mcp-token-created').exists()).toBe(true)
  })

  it('says that copying failed, but not in the dialog of the next token', async () => {
    await open()
    await makeOne()
    copy.mockResolvedValue(false)
    await at('mcp-token-copy').trigger('click')
    await flushPromises()
    expect(at('mcp-token-copy-failed').text()).toContain(L.copyFailed)

    await at('mcp-token-done').trigger('click')
    await makeOne()
    expect(at('mcp-token-created').exists()).toBe(true)
    expect(at('mcp-token-copy-failed').exists()).toBe(false)
  })

  it('a copy that ends after its dialog was closed says nothing in the dialog of the next token', async () => {
    let endFirstCopy: (done: boolean) => void = () => {}
    copy.mockReturnValueOnce(new Promise((resolve) => { endFirstCopy = resolve }))
    await open()
    await makeOne()
    await at('mcp-token-copy').trigger('click')
    await at('mcp-token-done').trigger('click')
    await fillIn()
    post.mockResolvedValue({ ...MADE, token: 'next-text:kb' })
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    resetCopied.mockClear()

    endFirstCopy(false)
    await flushPromises()
    expect(at('mcp-token-copy-failed').exists()).toBe(false)
    expect(resetCopied).toHaveBeenCalledTimes(1)
  })

  it('an older answer does not replace a newer list', async () => {
    let answerFirst: (value: unknown) => void = () => {}
    get.mockReturnValueOnce(new Promise((resolve) => { answerFirst = resolve }))
    await open()
    get.mockResolvedValue(listed(TOKEN, { ...TOKEN, token_id: 'id-2' }))
    await makeOne()
    answerFirst(listed())
    await flushPromises()
    expect(wrapper.text()).toContain('id-2')
  })
})
