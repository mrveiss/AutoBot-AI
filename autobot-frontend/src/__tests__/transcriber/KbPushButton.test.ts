// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Every user-visible string in the KB push control is a locale key (#17535),
 * and a failed push says so.
 *
 * The component rendered six English literals and imported no `useI18n`. Three
 * were template text, one was a `placeholder` attribute, and two were string
 * literals inside an interpolation -- which is why the repo's bare-literal
 * detector would have reported three of six had it been pointed at this tree:
 * it reads template text nodes and strips interpolations wholesale. These tests
 * assert the rendered output against `en.json`, so all six are covered by one
 * mechanism regardless of which template position they occupied.
 *
 * The push failure is here too. `push()` logged the error and told the user
 * nothing; the form closed on success and stayed open on failure, so the only
 * signal was a control that did not move.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { httpErrorFrom } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import de from '@/i18n/locales/de.json'

const kbPush = vi.fn()
const kbStatus = vi.fn()

vi.mock('@/composables/transcriber/useTranscriberApi', () => ({
  useTranscriberApi: () => ({ kbPush, kbStatus }),
}))

vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ isAdmin: true }) }))
const listCollections = vi.fn()
vi.mock('@/utils/ApiClient', () => ({ default: { call: (...args: unknown[]) => listCollections(...args) } }))

import KbPushButton from '@/components/transcriber/KbPushButton.vue'

const KB = en.transcriber.kbPush

// vue-i18n 11 requires app.use(); the component calls useI18n(), so a real
// plugin is installed with the real en.json rather than a stub -- the tests
// assert against the shipped wording, which a stub would let drift.
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

// German is loaded for one test that no English assertion can do. See
// `renders in German`, below.
const deI18n = createI18n({ legacy: false, locale: 'de', fallbackLocale: 'en', messages: { en, de } })

async function mountButton(pushed: boolean, plugin = i18n) {
  kbStatus.mockResolvedValue({ pushed })
  const wrapper = mount(KbPushButton, {
    props: { recordingId: 7 },
    global: { plugins: [plugin] },
  })
  await flushPromises()
  return wrapper
}

function byText(wrapper: ReturnType<typeof mount>, text: string) {
  return wrapper.findAll('button').find(b => b.text().includes(text))
}

function outcome(over: Record<string, unknown>) {
  const collection = { added: 0, already_present: 0, missing: 0 }
  return { status: 'ok', segments: 3, indexed: 2, duplicate: 1, failed: 0, collection, ...over }
}

async function pushInto(collection: string, answer: unknown) {
  kbPush.mockResolvedValue(answer)
  const wrapper = await mountButton(false)
  await byText(wrapper, KB.push)!.trigger('click')
  await wrapper.find('select').setValue(collection)
  await byText(wrapper, KB.confirm)!.trigger('click')
  await flushPromises()
  return wrapper.findAll('.kb-outcome').map((line) => line.text())
}

describe('KbPushButton: what each push answer says (#22861)', () => {
  beforeEach(() => {
    kbPush.mockReset()
    listCollections.mockResolvedValue({ collections: [{ id: 'c-1', name: 'Meetings' }] })
  })

  it('ok counts what was added', async () => {
    const lines = await pushInto('c-1', outcome({ collection: { added: 3, already_present: 0, missing: 0 } }))
    expect(lines).toEqual(['Added to the knowledge base: 2 new, 1 already there.'])
  })

  it('ok with nothing to add says it is already stored', async () => {
    const lines = await pushInto('c-1', outcome({ segments: 0, indexed: 0, duplicate: 0 }))
    expect(lines).toEqual([KB.alreadyStored])
  })

  it('partial says which part failed and that the collection was not joined', async () => {
    const collection = { added: 0, already_present: 0, missing: 2 }
    const lines = await pushInto('c-1', outcome({ status: 'partial', failed: 1, collection }))
    expect(lines).toEqual(['Only part was added: 2 of 3 parts. Push again to add the rest.', KB.collectionNotJoined])
  })

  it('sends no collection id when none is chosen, and reports a plain success', async () => {
    const lines = await pushInto('', outcome({}))
    expect(kbPush).toHaveBeenCalledExactlyOnceWith(7, undefined)
    expect(lines).toEqual(['Added to the knowledge base: 2 new, 1 already there.'])
  })

  it('partial from a long transcript stored in part says nothing about the collection', async () => {
    const lines = await pushInto('c-1', outcome({ status: 'partial', segments: 5, indexed: 2, duplicate: 0, failed: 3 }))
    expect(lines).toEqual(['Only part was added: 2 of 5 parts. Push again to add the rest.'])
  })

  it('failed says nothing was added', async () => {
    const lines = await pushInto('c-1', outcome({ status: 'failed', indexed: 0, duplicate: 0, failed: 3 }))
    expect(lines).toEqual([KB.allFailed])
  })

  it('keeps the form open on a failed answer and then shows why, in the user\'s words', async () => {
    kbPush.mockResolvedValue(outcome({ status: 'failed', indexed: 0, duplicate: 0, failed: 1 }))
    const wrapper = await mountButton(false)
    await byText(wrapper, KB.push)!.trigger('click')
    await byText(wrapper, KB.confirm)!.trigger('click')
    await flushPromises()
    expect(wrapper.find('.kb-push-form').exists()).toBe(true)
    expect(wrapper.emitted('pushed')).toHaveLength(1)

    // What the parent reads from the recording after `pushed`.
    await wrapper.setProps({
      addFailed: true,
      failureReason:
        'The knowledge base kept an earlier, nearly identical text, so this version was not added. ' +
        'Remove or edit the earlier entry, then push again.',
    })
    expect(wrapper.find('.kb-push-form').exists()).toBe(true)
    expect(wrapper.find('.kb-add-failed').text()).toContain(KB.similarKept)
    expect(wrapper.findAll('.kb-outcome')).toHaveLength(0)
  })

  it('never shows a reason it does not know as it came', async () => {
    kbStatus.mockResolvedValue({ pushed: false })
    const wrapper = mount(KbPushButton, {
      props: { recordingId: 7, addFailed: true, failureReason: 'Traceback: boom' },
      global: { plugins: [i18n] },
    })
    await flushPromises()

    expect(wrapper.text()).toContain(KB.handoverFailed)
    expect(wrapper.text()).not.toContain('boom')
  })

  it('offers a retry when the background run could not add the recording (#23731)', async () => {
    kbStatus.mockResolvedValue({ pushed: false })
    kbPush.mockResolvedValue(outcome({}))
    const wrapper = mount(KbPushButton, { props: { recordingId: 7, addFailed: true }, global: { plugins: [i18n] } })
    await flushPromises()

    expect(wrapper.find('.kb-add-failed').text()).toContain(KB.handoverFailed)
    await wrapper.find('.kb-retry').trigger('click')
    await flushPromises()
    expect(kbPush).toHaveBeenCalledExactlyOnceWith(7, undefined)
    expect(wrapper.emitted('pushed')).toHaveLength(1)
  })
})

describe('KbPushButton strings and failure reporting (#17535)', () => {
  beforeEach(() => {
    kbPush.mockReset()
    kbStatus.mockReset()
    listCollections.mockReset()
    listCollections.mockResolvedValue({ collections: [{ id: 'c-1', name: 'Meetings' }] })
  })

  it('renders the not-yet-pushed label from the locale file', async () => {
    const wrapper = await mountButton(false)

    expect(wrapper.text()).toContain(KB.push)
    // Guards the key path itself resolving -- an unresolved key renders as the
    // path in vue-i18n rather than throwing.
    expect(wrapper.text()).not.toContain('transcriber.kbPush')
  })

  it('renders in German, which a hardcoded English literal cannot do', async () => {
    // THE DISCRIMINATING TEST. Every other assertion here compares rendered
    // output against `en.json`, and `en.json` says the same words the removed
    // literals said -- so reverting `t('...push')` to `Push to KB` leaves them
    // all green. Only a non-English locale tells a translated string from an
    // English one, and this is the single mechanism that covers all six of the
    // strings #17535 named, in whichever template position each occupied.
    const wrapper = await mountButton(true, deI18n)
    const DE = de.transcriber.kbPush

    expect(wrapper.text()).toContain(DE.inKnowledgeBase)
    expect(wrapper.text()).toContain(DE.reindex)
    expect(wrapper.text()).not.toContain(KB.inKnowledgeBase)

    await byText(wrapper, DE.reindex)!.trigger('click')
    expect(wrapper.find('label').text()).toContain(DE.collection)
    expect(byText(wrapper, DE.confirm)).toBeDefined()
  })

  it('renders the in-knowledge-base state and its re-index action from the locale file', async () => {
    const wrapper = await mountButton(true)

    expect(wrapper.text()).toContain(KB.inKnowledgeBase)
    expect(byText(wrapper, KB.reindex)).toBeDefined()
  })

  it('offers the collections by name and sends the chosen id (#17533)', async () => {
    kbPush.mockResolvedValue(outcome({}))
    const wrapper = await mountButton(false)
    await byText(wrapper, KB.push)!.trigger('click')

    expect(wrapper.find('input').exists()).toBe(false)
    expect(wrapper.findAll('option').map((o) => o.text())).toEqual([KB.noCollection, 'Meetings'])
    await wrapper.find('select').setValue('c-1')
    await byText(wrapper, KB.confirm)!.trigger('click')
    await flushPromises()

    expect(kbPush).toHaveBeenCalledExactlyOnceWith(7, 'c-1')
    expect(wrapper.emitted('pushed')).toHaveLength(1)
  })

  it('translates the confirm label and its pending form, both interpolated literals before', async () => {
    kbPush.mockImplementation(() => new Promise(() => {}))
    const wrapper = await mountButton(false)
    await byText(wrapper, KB.push)!.trigger('click')

    expect(byText(wrapper, KB.confirm)).toBeDefined()

    await byText(wrapper, KB.confirm)!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(KB.pushing)
    expect(wrapper.text()).not.toContain(KB.confirm)
  })

  it('reports a failed push instead of leaving the form unchanged', async () => {
    kbPush.mockRejectedValue(new Error('boom'))
    const wrapper = await mountButton(false)
    await byText(wrapper, KB.push)!.trigger('click')
    await byText(wrapper, KB.confirm)!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(KB.pushFailed)
    expect(wrapper.find('[role="alert"]').exists()).toBe(true)
  })

  it('says nothing about failure after a push that worked', async () => {
    // Contrast case: without it, an error line rendered unconditionally
    // satisfies the assertion above.
    kbPush.mockResolvedValue(undefined)
    const wrapper = await mountButton(false)
    await byText(wrapper, KB.push)!.trigger('click')
    await byText(wrapper, KB.confirm)!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).not.toContain(KB.pushFailed)
  })
})

describe('KbPushButton: a push while the background run is adding the recording (#23731)', () => {
  const SIMILAR =
    'The knowledge base kept an earlier, nearly identical text, so this version was not added. ' +
    'Remove or edit the earlier entry, then push again.'
  const pushedAt = (at: string | null) => ({ pushed: at !== null, pushed_at: at })

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout'] })
    kbPush.mockReset()
    kbStatus.mockReset()
    listCollections.mockResolvedValue({ collections: [] })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  async function refusal() {
    kbPush.mockRejectedValue(await httpErrorFrom(new Response('{"detail":"server words"}', { status: 409 })))
  }

  async function mounted(at: string | null, props: Record<string, unknown> = {}) {
    kbStatus.mockResolvedValue(pushedAt(at))
    const wrapper = mount(KbPushButton, { props: { recordingId: 7, ...props }, global: { plugins: [i18n] } })
    await flushPromises()
    await refusal()
    return wrapper
  }

  async function confirm(wrapper: ReturnType<typeof mount>, opener: string) {
    await byText(wrapper, opener)!.trigger('click')
    await byText(wrapper, KB.confirm)!.trigger('click')
    await flushPromises()
  }

  async function pass(ms: number) {
    await vi.advanceTimersByTimeAsync(ms)
    await flushPromises()
  }

  async function expectNoMorePolls() {
    kbStatus.mockClear()
    await pass(60000)
    expect(kbStatus).not.toHaveBeenCalled()
  }

  it('says so with the form open, and shows it as added once it is', async () => {
    const wrapper = await mounted(null)
    await confirm(wrapper, KB.push)
    expect(wrapper.find('.kb-push-form').exists()).toBe(true)
    expect(wrapper.find('.kb-being-added').text()).toBe(KB.beingAdded)
    expect(wrapper.text()).not.toContain(KB.pushFailed)
    expect(wrapper.text()).not.toContain('server words')

    kbStatus.mockResolvedValue(pushedAt('2026-01-02T00:00:00'))
    await pass(4000)

    expect(wrapper.find('.kb-pushed-badge').exists()).toBe(true)
    expect(wrapper.find('.kb-being-added').exists()).toBe(false)
    expect(wrapper.find('.kb-push-form').exists()).toBe(false)
    expect(wrapper.emitted('pushed')).toHaveLength(1)
    await expectNoMorePolls()
  })

  it('stops waiting when the recording then reports that the add failed', async () => {
    const wrapper = await mounted(null)
    await confirm(wrapper, KB.push)
    await wrapper.setProps({ addFailed: true })

    expect(wrapper.find('.kb-being-added').exists()).toBe(false)
    await expectNoMorePolls()
  })

  it('gives up on a retry when the other add fails the same way again', async () => {
    const wrapper = await mounted(null, { addFailed: true, failureReason: SIMILAR })
    await wrapper.find('.kb-retry').trigger('click')
    await flushPromises()
    await pass(299000)
    expect(wrapper.find('.kb-being-added').exists()).toBe(true)

    await pass(1000)

    expect(wrapper.find('.kb-being-added').exists()).toBe(false)
    expect(wrapper.find('.kb-gave-up').text()).toBe(KB.addNotFinished)
    await expectNoMorePolls()
  })

  it('gives up when the worker died and nothing is ever recorded', async () => {
    const wrapper = await mounted(null)
    await confirm(wrapper, KB.push)
    await pass(300000)

    expect(wrapper.find('.kb-gave-up').exists()).toBe(true)
    expect(wrapper.find('.kb-push-form').exists()).toBe(true)
    await expectNoMorePolls()
  })

  it('waits for a later push when an already pushed recording is indexed again', async () => {
    const wrapper = await mounted('2026-01-01T00:00:00')
    await confirm(wrapper, KB.reindex)
    await pass(4000)
    expect(wrapper.find('.kb-being-added').exists()).toBe(true)

    kbStatus.mockResolvedValue(pushedAt('2026-01-02T00:00:00'))
    await pass(4000)

    expect(wrapper.find('.kb-being-added').exists()).toBe(false)
    expect(wrapper.find('.kb-gave-up').exists()).toBe(false)
    await expectNoMorePolls()
  })
})
