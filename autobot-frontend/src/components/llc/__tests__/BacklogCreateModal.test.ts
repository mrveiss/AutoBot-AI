// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #18978: every work item belongs to a project, so the backlog create form needs one.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { defineComponent, h } from 'vue'

const post = vi.fn()

// The kit's modal chrome is not under test; a stand-in that renders its body and
// actions slots keeps this test off the kit's other dependencies.
vi.mock('@autobot/ui', () => ({
  BaseInput: defineComponent({
    inheritAttrs: false,
    props: { modelValue: String, type: { type: String, default: 'text' }, label: String, error: String },
    emits: ['update:modelValue'],
    setup: (p, { emit, attrs }) => () =>
      h('div', [
        h('input', {
          ...attrs,
          type: p.type,
          value: p.modelValue,
          onInput: (e: Event) => emit('update:modelValue', (e.target as HTMLInputElement).value),
        }),
        p.error ? h('span', { role: 'alert' }, p.error) : null,
      ]),
  }),
  BaseFormField: defineComponent({
    props: { label: String },
    setup: (_p, { slots }) => () => h('div', [slots.default?.({ id: 'f' })]),
  }),
  BaseButton: defineComponent({
    props: { disabled: Boolean },
    setup: (p, { slots }) => () => h('button', { disabled: p.disabled }, slots.default?.()),
  }),
  BaseAlert: defineComponent({
    props: { message: String },
    setup: (p) => () => h('p', { role: 'alert' }, p.message),
  }),
  BaseModal: defineComponent({
    props: { modelValue: Boolean, title: String, locked: Boolean },
    setup: (p, { slots }) => () => h('div', { 'data-locked': String(p.locked) }, [slots.default?.(), slots.actions?.()]),
  }),
}))

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ post }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import BacklogCreateModal from '../BacklogCreateModal.vue'

const i18n = createI18n({
  legacy: false,
  locale: 'en',
  fallbackLocale: 'en',
  messages: { en: {} },
  missingWarn: false,
  fallbackWarn: false,
})
// BaseModal teleports to body; render it inline so wrapper.find() reaches the form.
const mountOpts = { global: { plugins: [i18n], stubs: { teleport: true } } }

const PROJECTS = [
  { id: 'p-1', name: 'Alpha' },
  { id: 'p-2', name: 'Beta' },
]

function mountForm(props: Record<string, unknown> = {}) {
  return mount(BacklogCreateModal, {
    props: {
      modelValue: true,
      companyId: 'c1',
      projects: PROJECTS,
      loadingProjects: false,
      defaultProjectId: '',
      ...props,
    },
    ...mountOpts,
  })
}

const createButton = (w: ReturnType<typeof mountForm>) =>
  w.findAll('button').find((b) => b.text() === 'common.create')!

describe('BacklogCreateModal (#18978)', () => {
  beforeEach(() => {
    post.mockReset()
    post.mockResolvedValue({ id: 'wi-1', title: 'T' })
  })

  it('keeps Create disabled until a project is chosen', async () => {
    const w = mountForm()
    await w.find('input[type="text"]').setValue('A title')
    expect(createButton(w).attributes('disabled')).toBeDefined()

    await w.find('select').setValue('p-2')
    expect(createButton(w).attributes('disabled')).toBeUndefined()
  })

  it('posts the chosen project_id', async () => {
    const w = mountForm()
    await w.find('input[type="text"]').setValue('A title')
    await w.find('select').setValue('p-2')
    await createButton(w).trigger('click')
    await flushPromises()

    expect(post).toHaveBeenCalledWith(
      '/api/llc/work-items',
      expect.objectContaining({ company_id: 'c1', title: 'A title', project_id: 'p-2' }),
    )
    expect(w.emitted('created')).toHaveLength(1)
  })

  it('prefills the project from the backlog filter', async () => {
    const w = mountForm({ defaultProjectId: 'p-1' })
    await w.find('input[type="text"]').setValue('A title')
    expect(createButton(w).attributes('disabled')).toBeUndefined()
    await createButton(w).trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/llc/work-items', expect.objectContaining({ project_id: 'p-1' }))
  })

  it('tells the user what to do when the company has no project, and cannot create', async () => {
    const w = mountForm({ projects: [] })
    await w.find('input[type="text"]').setValue('A title')
    expect(w.text()).toContain('llc.backlog.noProjectsHint')
    expect(createButton(w).attributes('disabled')).toBeDefined()
    expect(post).not.toHaveBeenCalled()
  })

  it('cannot be closed while the create is under way, so its answer is not lost (#12695)', async () => {
    let answer: (item: unknown) => void = () => {}
    post.mockReturnValue(new Promise(resolve => { answer = resolve }))
    const w = mountForm({ defaultProjectId: 'p-1' })
    const cancel = () => w.findAll('button').find((b) => b.text() === 'common.cancel')!
    await w.find('input[type="text"]').setValue('A title')
    expect(w.find('[data-locked]').attributes('data-locked')).toBe('false')

    await createButton(w).trigger('click')
    expect(w.find('[data-locked]').attributes('data-locked')).toBe('true')
    expect(cancel().attributes('disabled')).toBeDefined()

    answer({ id: 'wi-1', title: 'A title' })
    await flushPromises()
    expect(w.emitted('created')).toHaveLength(1)
    expect(cancel().attributes('disabled')).toBeUndefined()
  })

  it('reopening after Cancel takes the current filter, not the earlier choice', async () => {
    const w = mountForm({ defaultProjectId: 'p-1' })
    await w.find('select').setValue('p-2')
    await w.setProps({ modelValue: false })
    await w.setProps({ defaultProjectId: 'p-1', modelValue: true })
    expect((w.find('select').element as HTMLSelectElement).value).toBe('p-1')
  })

  it('keeps a choice made in the open form when the project list arrives late', async () => {
    const w = mountForm({ projects: PROJECTS.slice(0, 1) })
    await w.find('select').setValue('p-1')
    await w.setProps({ projects: PROJECTS, defaultProjectId: 'p-2' })
    expect((w.find('select').element as HTMLSelectElement).value).toBe('p-1')
  })

  it('suggest-AC POSTs title/description (never company_id) and lists the suggestions', async () => {
    const w = mountForm()
    await w.find('input[type="text"]').setValue('New PBI')
    await w.find('textarea').setValue('desc')
    const suggest = w.findAll('button').find((b) => b.text().includes('llc.backlog.suggestAcs'))!
    post.mockResolvedValueOnce({ suggestions: ['Given X', 'When Y'] })
    await suggest.trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/llc/work-items/suggest-ac', {
      title: 'New PBI',
      description: 'desc',
    })
    expect(w.text()).toContain('Given X')
    expect(w.text()).toContain('When Y')
  })

  it('tells a failed suggestion request apart from an empty answer', async () => {
    const w = mountForm()
    await w.find('input[type="text"]').setValue('T')
    const suggest = w.findAll('button').find((b) => b.text().includes('llc.backlog.suggestAcs'))!
    post.mockResolvedValueOnce({ suggestions: [] })
    await suggest.trigger('click')
    await flushPromises()
    expect(w.text()).not.toContain('llc.backlog.suggestAcsFailed')
    post.mockRejectedValueOnce(new Error('down'))
    await suggest.trigger('click')
    await flushPromises()
    expect(w.text()).toContain('llc.backlog.suggestAcsFailed')
  })

  it('shows a load failure with a retry, not the no-project hint', async () => {
    const w = mountForm({ projects: [], projectsFailed: true })
    expect(w.text()).toContain('llc.backlog.projectsLoadFailed')
    expect(w.text()).not.toContain('llc.backlog.noProjectsHint')
    await w.find('[data-testid="retry-projects"]').trigger('click')
    expect(w.emitted('retry-projects')).toHaveLength(1)
  })

  it('refuses a fractional or negative story-point value with a field error and no request (#20930)', async () => {
    const w = mountForm({ defaultProjectId: 'p-1' })
    await w.find('input[type="text"]').setValue('A title')
    for (const bad of ['1.5', '-2']) {
      await w.find('input[type="number"]').setValue(bad)
      expect(w.text()).toContain('llc.backlog.storyPointsWholeNumber')
      expect(createButton(w).attributes('disabled')).toBeDefined()
    }
    await w.find('input[type="number"]').setValue('5')
    expect(w.text()).not.toContain('llc.backlog.storyPointsWholeNumber')
    await createButton(w).trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/llc/work-items', expect.objectContaining({ story_points: 5 }))
  })

  it('drops a chosen project that a replaced project list no longer holds (#20930)', async () => {
    const w = mountForm({ defaultProjectId: '' })
    await w.find('input[type="text"]').setValue('A title')
    await w.find('select').setValue('p-2')
    await w.setProps({ projects: [{ id: 'other-company-project', name: 'Gamma' }] })
    expect(createButton(w).attributes('disabled')).toBeDefined()
  })
})
