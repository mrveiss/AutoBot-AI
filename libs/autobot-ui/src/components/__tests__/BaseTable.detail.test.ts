// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// BaseTable rows that open to show details (#14778): the button works from the keyboard and says
// whether its row is open, and the app owns which rows are open.

import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { h } from 'vue'
import BaseTable, { type BaseTableColumn, type TableRow } from '../BaseTable.vue'

const COLUMNS: BaseTableColumn[] = [{ key: 'name', label: 'Name' }, { key: 'role', label: 'Role' }]
const ROWS = [{ id: 1, name: 'Bravo', role: 'web' }, { id: 2, name: 'Alpha', role: 'db' }]

const make = (props: Record<string, unknown> = {}, slots: Record<string, unknown> = {}) =>
  mount(BaseTable, {
    props: { columns: COLUMNS, rows: ROWS, detailLabel: (row: TableRow) => `Details of ${row.name}`, ...props },
    slots: { detail: ({ row }: { row: TableRow }) => h('p', `About ${row.name}`), ...slots } as never,
  })
const TOGGLE = '[data-slot="table-toggle"]'
const DETAIL = '[data-slot="table-detail"]'

describe('BaseTable row details (#14778)', () => {
  it('starts every row with a named, closed button', () => {
    const toggles = make().findAll(TOGGLE)
    expect(toggles.map((b) => b.attributes('aria-label'))).toEqual(['Details of Bravo', 'Details of Alpha'])
    expect(toggles.map((b) => b.attributes('aria-expanded'))).toEqual(['false', 'false'])
  })

  it('shows the details of the open row only, across the whole table', () => {
    const w = make({ expandedKeys: [2] })
    expect(w.findAll(DETAIL).map((d) => d.text())).toEqual(['About Alpha'])
    expect(w.findAll(TOGGLE).map((b) => b.attributes('aria-expanded'))).toEqual(['false', 'true'])
    expect(w.find(DETAIL).attributes('colspan')).toBe(String(w.findAll('thead tr > *').length))
  })

  it('asks the app once per click, on the button and on the row', async () => {
    const w = make()
    await w.findAll(TOGGLE)[0].trigger('click')
    expect(w.emitted('toggle-detail')).toEqual([[1, ROWS[0]]])
    await w.findAll('[data-slot="table-row"]')[1].find('[data-slot="table-cell"]').trigger('click')
    expect(w.emitted('toggle-detail')).toEqual([[1, ROWS[0]], [2, ROWS[1]]])
  })

  it('leaves a click on a control inside the row to that control', async () => {
    const w = make({}, { actions: () => h('button', { class: 'own' }, 'Delete') })
    await w.find('.own').trigger('click')
    expect(w.emitted('toggle-detail')).toBeUndefined()
  })

  it('adds no button and no click to a table without details', async () => {
    const w = mount(BaseTable, { props: { columns: COLUMNS, rows: ROWS, expandedKeys: [1] } })
    expect(w.find(TOGGLE).exists()).toBe(false)
    expect(w.find(DETAIL).exists()).toBe(false)
    await w.find('[data-slot="table-row"]').trigger('click')
    expect(w.emitted('toggle-detail')).toBeUndefined()
  })

  it('warns when the button would have no accessible name', () => {
    const spy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    make({ detailLabel: undefined })
    expect(spy.mock.calls.flat().join(' ')).toContain('detailLabel')
    spy.mockRestore()
  })
})
