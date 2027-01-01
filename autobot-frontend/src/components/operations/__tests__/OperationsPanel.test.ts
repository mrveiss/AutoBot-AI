// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * OperationsPanel mounted with its real OperationsList and OperationDetail
 * (#4270, #24445): selection, the two panes and the events the panel passes up.
 */
import { describe, it, expect } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import type { Operation } from '@/types/operations'
import OperationsPanel from '../OperationsPanel.vue'
import OperationsList from '../OperationsList.vue'
import OperationDetail from '../OperationDetail.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

const running: Operation = {
  operation_id: 'op-1',
  name: 'Codebase Indexing',
  description: 'Indexing the entire codebase',
  operation_type: 'codebase_indexing',
  status: 'running',
  priority: 'normal',
  progress: 45,
  current_step: 'Processing files...',
  estimated_items: 1000,
  processed_items: 450,
  created_at: '2026-04-13T10:00:00Z',
  started_at: '2026-04-13T10:05:00Z',
  completed_at: null,
  error_message: null,
  context: { source: 'manual' },
  checkpoints_count: 5,
  can_resume: true,
}
const completed: Operation = {
  ...running,
  operation_id: 'op-2',
  name: 'KB Population',
  status: 'completed',
  progress: 100,
  current_step: '',
  context: {},
  checkpoints_count: 0,
  can_resume: false,
}
const paused: Operation = { ...running, operation_id: 'op-3', name: 'Security Scan', status: 'paused' }

function mountPanel(props: Partial<InstanceType<typeof OperationsPanel>['$props']> = {}) {
  return mount(OperationsPanel, {
    props: { operations: [running, completed, paused], totalCount: 3, ...props },
    global: { plugins: [i18n], stubs: { Icon: true } },
  })
}

const rows = (wrapper: VueWrapper) => wrapper.findAll('.operation-row')
const detail = (wrapper: VueWrapper) => wrapper.findComponent(OperationDetail)

describe('OperationsPanel', () => {
  it('lists every operation and starts with no detail open', () => {
    const wrapper = mountPanel()
    expect(wrapper.findComponent(OperationsList).exists()).toBe(true)
    expect(rows(wrapper).map((row) => row.find('.operation-name').text())).toEqual([
      'Codebase Indexing',
      'KB Population',
      'Security Scan',
    ])
    expect(detail(wrapper).exists()).toBe(false)
    expect(wrapper.find('.empty-detail').text()).toContain(en.operations.panel.selectOperation)
  })

  it('opens the clicked operation in the detail pane and follows a second click', async () => {
    const wrapper = mountPanel()
    await rows(wrapper)[0].trigger('click')

    expect(detail(wrapper).find('h3').text()).toBe('Codebase Indexing')
    expect(detail(wrapper).text()).toContain('45%')
    expect(detail(wrapper).text()).toContain('Processing files...')
    expect(rows(wrapper)[0].classes()).toContain('row-selected')

    await rows(wrapper)[1].trigger('click')
    expect(detail(wrapper).find('h3').text()).toBe('KB Population')
    expect(rows(wrapper)[0].classes()).not.toContain('row-selected')
  })

  it('closes the detail pane from its close button', async () => {
    const wrapper = mountPanel()
    await rows(wrapper)[0].trigger('click')
    await detail(wrapper).find('.close-btn').trigger('click')

    expect(detail(wrapper).exists()).toBe(false)
    expect(wrapper.find('.empty-detail').exists()).toBe(true)
  })

  it('passes cancel, resume and refresh from the detail pane to its parent', async () => {
    const wrapper = mountPanel()
    await rows(wrapper)[2].trigger('click')
    await detail(wrapper).find('.cancel-btn').trigger('click')
    await detail(wrapper).find('.resume-btn').trigger('click')
    await detail(wrapper).find('.refresh-btn').trigger('click')

    expect(wrapper.emitted('cancel')).toEqual([['op-3']])
    expect(wrapper.emitted('resume')).toEqual([['op-3']])
    expect(wrapper.emitted('refresh')).toEqual([['op-3']])
  })

  it('offers neither cancel nor resume for a completed operation', async () => {
    const wrapper = mountPanel()
    await rows(wrapper)[1].trigger('click')

    expect(detail(wrapper).find('.cancel-btn').exists()).toBe(false)
    expect(detail(wrapper).find('.resume-btn').exists()).toBe(false)
    expect(rows(wrapper)[1].find('.cancel-btn').exists()).toBe(false)
  })

  it('passes cancel and resume from a list row without opening it', async () => {
    const wrapper = mountPanel()
    await rows(wrapper)[2].find('.cancel-btn').trigger('click')
    await rows(wrapper)[2].find('.resume-btn').trigger('click')

    expect(wrapper.emitted('cancel')).toEqual([['op-3']])
    expect(wrapper.emitted('resume')).toEqual([['op-3']])
    expect(detail(wrapper).exists()).toBe(false)
  })

  it('passes a filter change and the clearing of it to its parent', async () => {
    const wrapper = mountPanel()
    await wrapper.find('.filter-select').setValue('running')
    await wrapper.find('.clear-filters-btn').trigger('click')

    expect(wrapper.emitted('update:filter')).toEqual([[{ status: 'running', operation_type: undefined, limit: 50 }]])
    expect(wrapper.emitted('clear-filter')).toHaveLength(1)
  })

  it('keeps the selected operation open, with its new values, when the list updates', async () => {
    const wrapper = mountPanel()
    await rows(wrapper)[0].trigger('click')
    await wrapper.setProps({ operations: [{ ...running, progress: 50 }, completed] })

    expect(detail(wrapper).find('h3').text()).toBe('Codebase Indexing')
    expect(detail(wrapper).text()).toContain('50%')
  })

  it('shows the loading state instead of the table', () => {
    const wrapper = mountPanel({ loading: true })
    expect(wrapper.find('.loading-state').exists()).toBe(true)
    expect(rows(wrapper)).toHaveLength(0)
  })

  it('shows the empty message it was given when there are no operations', () => {
    const wrapper = mountPanel({ operations: [], totalCount: 0, emptyMessage: 'Nothing queued' })
    expect(wrapper.find('.operations-list .empty-state').text()).toContain('Nothing queued')
  })
})
