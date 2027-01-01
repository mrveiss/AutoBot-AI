// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24369: table rows are in normal flow, so the rows left out are stood in for by spacer rows, not by moving
// the rendered ones with `translateY` inside a `tbody` of the full height.

import { describe, expect, it } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import FindingsTable from '../FindingsTable.vue'

const ROW_PX = 50
const COUNT = 100

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en: {} }, missingWarn: false, fallbackWarn: false })

const findings = Array.from({ length: COUNT }, (_, i) => ({
  severity: 'low' as const,
  file_path: 'src/a.py',
  line_number: i,
  message: `finding ${i}`,
}))

async function mountScrolledTo(scrollTop: number) {
  const wrapper = mount(FindingsTable, {
    props: { findings, loading: false, emptyMessage: 'none' },
    global: { plugins: [i18n], stubs: { Icon: true } },
  })
  await flushPromises()
  const container = wrapper.get('.table-container').element
  // jsdom ignores an assignment to scrollTop
  Object.defineProperty(container, 'scrollTop', { value: scrollTop, configurable: true })
  container.dispatchEvent(new Event('scroll'))
  await flushPromises()
  return wrapper
}

describe('FindingsTable virtual rows (#24369)', () => {
  it('keeps the place of the rows left out with spacers hidden from assistive technology', async () => {
    const wrapper = await mountScrolledTo(1000)

    const rows = wrapper.findAll('tr.finding-row')
    const lines = rows.map((row) => Number(row.get('code').text().split(':').at(-1)))
    const spacers = wrapper.findAll('.spacer-row[aria-hidden="true"] td')

    expect(lines[0]).toBeGreaterThan(0)
    expect(spacers.map((cell) => (cell.element as HTMLElement).style.height)).toEqual([
      `${lines[0] * ROW_PX}px`,
      `${(COUNT - 1 - lines[lines.length - 1]) * ROW_PX}px`,
    ])
    expect(rows.every((row) => row.attributes('style') === `height: ${ROW_PX}px;`)).toBe(true)
    expect(wrapper.get('tbody').attributes('style')).toBeUndefined()
  })

  it('needs no spacer above when the list is at its top', async () => {
    const wrapper = await mountScrolledTo(0)

    const first = wrapper.get('tbody tr')
    expect(first.classes()).toContain('finding-row')
    expect(wrapper.findAll('.spacer-row')).toHaveLength(1)
  })
})
