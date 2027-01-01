// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Author: mrveiss
/** The folder analysis of the Dev Tools page (#20973). */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import i18n from '@/i18n'

const get = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { get } }))

import DevSpeedupAnalysis from '@/components/dev-speedup/DevSpeedupAnalysis.vue'

const deadCode = (count: number, capped: boolean) => ({
  results: {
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
  get.mockResolvedValue(answer)
  const wrapper = mount(DevSpeedupAnalysis, { global: { plugins: [i18n] } })
  expect(wrapper.text()).toContain('Nothing has been run yet.')
  await wrapper.find('input').setValue('src')
  await wrapper.find('select').setValue('dead-code')
  expect(get).not.toHaveBeenCalled()
  await wrapper.find('form').trigger('submit')
  await flushPromises()
  expect(get).toHaveBeenCalledTimes(1)
  return wrapper
}

describe('DevSpeedupAnalysis', () => {
  beforeEach(() => {
    get.mockReset()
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
})
