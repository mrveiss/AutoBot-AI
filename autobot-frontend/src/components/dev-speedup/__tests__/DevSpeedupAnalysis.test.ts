// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Author: mrveiss
/** The folder analysis of the Dev Tools page (#20973). */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { HttpError } from '@autobot/ui'
import i18n, { loadLocaleMessages } from '@/i18n'

const call = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { call } }))

import DevSpeedupAnalysis from '@/components/dev-speedup/DevSpeedupAnalysis.vue'

const files = { seen: 1, read: 1, not_read: 0, removed: 0, failed_to_index: 0, left_out_large: 0 }

const deadCode = (count: number, capped: boolean, seen: Partial<typeof files> = {}) => ({
  results: {
    files: { ...files, ...seen },
    potential_dead_code: Array.from({ length: count }, (_, i) => ({
      type: 'Dead if conditions',
      file: 'a.py',
      line: i + 1,
      content: '<b>if False:</b>',
      suggestion: 'Review',
    })),
    total_issues: count,
    capped,
  },
})

async function runDeadCode(answer: unknown) {
  call.mockResolvedValue(answer)
  const wrapper = mount(DevSpeedupAnalysis, { global: { plugins: [i18n] } })
  expect(wrapper.text()).toContain('Nothing has been run yet.')
  await wrapper.find('input').setValue('src')
  await wrapper.find('select').setValue('dead-code')
  expect(call).not.toHaveBeenCalled()
  await wrapper.find('form').trigger('submit')
  await flushPromises()
  expect(call).toHaveBeenCalledTimes(1)
  return wrapper
}

describe('DevSpeedupAnalysis', () => {
  beforeEach(async () => {
    await loadLocaleMessages('en')
    call.mockReset()
  })

  it('runs on the button only, bounds the rows and says a capped count is a floor', async () => {
    const wrapper = await runDeadCode(deadCode(120, true))

    expect(wrapper.text()).toContain('Findings: at least 120')
    expect(wrapper.text()).toContain('Showing 100 of at least 120.')
    expect(wrapper.text()).toContain('a.py:100')
    expect(wrapper.text()).not.toContain('a.py:101')
    expect(wrapper.find('pre').text()).toBe('<b>if False:</b>') // shown as text, never as markup
  })

  it('says that nothing was found, and discards the answer when the folder changes', async () => {
    const wrapper = await runDeadCode(deadCode(0, false))
    expect(wrapper.text()).toContain('The analysis ran and found nothing.')

    await wrapper.find('input').setValue('other')

    expect(wrapper.text()).toContain('Nothing has been run yet.')
  })

  it('says which files were not looked at, and does not call that finding nothing', async () => {
    const wrapper = await runDeadCode(deadCode(0, false, { left_out_large: 2 }))

    expect(wrapper.text()).toContain('Files left out because they are too large: 2')
    expect(wrapper.text()).toContain('Some files were not looked at.')
    expect(wrapper.text()).not.toContain('The analysis ran and found nothing.')
  })

  it('says that nothing was read, which is not finding nothing', async () => {
    const wrapper = await runDeadCode(deadCode(0, false, { read: 0 }))

    expect(wrapper.text()).toContain('No file was read, so there is no result.')
    expect(wrapper.text()).not.toContain('found nothing')
  })

  it('announces the total in one line and keeps the table out of the live region', async () => {
    const wrapper = await runDeadCode(deadCode(2, false))

    const live = wrapper.findAll('[aria-live]')
    expect(live).toHaveLength(1)
    expect(live[0].text()).toBe('The analysis finished. Findings: 2')
    expect(live[0].find('table').exists()).toBe(false)
  })

  it('words the counts as floors when a file could not be read', async () => {
    const wrapper = await runDeadCode(deadCode(1, false, { not_read: 1 }))

    expect(wrapper.text()).toContain('Findings: at least 1')
  })

  it('keeps a shortened duplicate total exact and counts the places that are not listed', async () => {
    call.mockResolvedValue({
      results: {
        files,
        total_duplicates: 1,
        capped: true,
        function_duplicates: [],
        code_block_duplicates: [
          { content_preview: '', locations: [['a.py', 1], ['b.py', 2]], total_places: 25, capped: true, size_lines: 5 },
        ],
      },
    })
    const wrapper = mount(DevSpeedupAnalysis, { global: { plugins: [i18n] } })
    await wrapper.find('input').setValue('src')
    await wrapper.find('select').setValue('duplicates')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(wrapper.text()).toContain('Findings: 1')
    expect(wrapper.text()).toContain('5 lines repeated in 25 places')
    expect(wrapper.text()).toContain('More places: 23')
    expect(wrapper.text()).toContain('No preview is available.')
  })

  it('shows a failed analysis as a failure that can be tried again', async () => {
    call.mockRejectedValueOnce(HttpError.withDetail(500, 'Server Error', 'Dead code detection failed'))
    call.mockResolvedValueOnce(deadCode(0, false))
    const wrapper = mount(DevSpeedupAnalysis, { global: { plugins: [i18n] } })
    await wrapper.find('input').setValue('src')
    await wrapper.find('select').setValue('dead-code')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(wrapper.text()).toContain('Dead code detection failed')
    expect(wrapper.text()).not.toContain('found nothing')

    await wrapper.find('.analysis-retry').trigger('click')
    await flushPromises()

    expect(call).toHaveBeenCalledTimes(2)
  })
})
