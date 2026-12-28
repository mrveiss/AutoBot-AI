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
vi.mock('@/composables/useVirtualList', () => ({
  useVirtualList: (items: { value: unknown[] }) => ({
    containerRef: ref(null),
    totalHeight: ref(ROW * 20),
    visibleItems: computed(() => items.value.map((data, i) => ({ data, index: FIRST_SHOWN + i, offset: (FIRST_SHOWN + i) * ROW }))),
  }),
}))

beforeAll(() => {
  i18n.global.setLocaleMessage('en', en as never)
  i18n.global.locale.value = 'en'
})

describe('the table of findings', () => {
  const finding = (n: number) => ({ severity: 'high' as const, file_path: `a/b${n}.py`, line_number: n, message: `m${n}` })

  it('moves every row by the rows left out above, not each by its own place as well', () => {
    const wrapper = mount(FindingsTable, {
      props: { findings: [1, 2, 3].map(finding), loading: false, emptyMessage: '' },
      global: { plugins: [i18n] },
    })
    const rows = wrapper.findAll('tr.finding-row').map((row) => (row.element as HTMLElement).style.transform)
    expect(rows).toEqual(Array(3).fill(`translateY(${FIRST_SHOWN * ROW}px)`))
  })
})

describe('the gauge of a health score', () => {
  it.each([30, 80, 100])('draws %s points as a part of the half circle', (score) => {
    const wrapper = mount(HealthScoreGauge, { props: { score, grade: 'B', label: 'Health' } })
    // "A rx ry rotation large-arc sweep x y": the large arc would leave the half circle
    expect(wrapper.get('.score-arc').attributes('d')).toMatch(/ A 50 50 0 0 1 /)
  })
})
