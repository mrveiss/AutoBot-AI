// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #24015: faults of the code analysis screen that only a look at it showed.
import { beforeAll, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { computed, ref } from 'vue'
import i18n from '@/i18n'
import en from '@/i18n/locales/en.json'
import FindingsTable from '../code-intelligence/FindingsTable.vue'
import HealthScoreGauge from '../HealthScoreGauge.vue'

const ROW = 50
const FIRST_SHOWN = 4
const ALL = 20
vi.mock('@/composables/useVirtualList', () => ({
  useVirtualList: (items: { value: unknown[] }) => ({
    containerRef: ref(null),
    totalHeight: ref(ROW * ALL),
    visibleItems: computed(() =>
      items.value.map((data, i) => ({ data, index: FIRST_SHOWN + i, offset: (FIRST_SHOWN + i) * ROW })),
    ),
  }),
}))

beforeAll(() => {
  i18n.global.setLocaleMessage('en', en as never)
  i18n.global.locale.value = 'en'
})

describe('the table of findings', () => {
  const place = (n: number) => ({ file_path: `a/b${n}.py`, line_number: n })
  const finding = (n: number) => ({ severity: 'high' as const, message: `m${n}`, ...place(n) })

  it('leaves the height of the rows not shown above and below, and gives a row its own height only', () => {
    const wrapper = mount(FindingsTable, {
      props: { findings: [1, 2, 3].map(finding), loading: false, emptyMessage: '' },
      global: { plugins: [i18n] },
    })
    const spacers = wrapper.findAll('.spacer-row td').map((cell) => (cell.element as HTMLElement).style.height)
    expect(spacers).toEqual([`${FIRST_SHOWN * ROW}px`, `${(ALL - FIRST_SHOWN - 3) * ROW}px`])
    expect(wrapper.get('tbody').attributes('style')).toBeUndefined()
    expect(wrapper.findAll('tr.finding-row').map((row) => row.attributes('style'))).toEqual(Array(3).fill(`height: ${ROW}px;`))
    expect(wrapper.get('tr.finding-row td.col-file').attributes('title')).toBe('a/b1.py:1')
  })
})

describe('the gauge of a health score', () => {
  it.each([30, 80, 100])('draws %s points as a part of the half circle', (score) => {
    const wrapper = mount(HealthScoreGauge, { props: { score, grade: 'B', label: 'Health' } })
    // "A rx ry rotation large-arc sweep x y": the large arc would leave the half circle
    expect(wrapper.get('.score-arc').attributes('d')).toMatch(/ A 50 50 0 0 1 /)
  })
})
