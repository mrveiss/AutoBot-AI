<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BaseTable -- the one data table for both apps (#14778, refined-UI spec 4.6).
  A real <table> with `th scope`, inside an overflow-x:auto container so a wide
  table scrolls instead of squeezing. Token-only (--aui-table-*); no shadows.

  Columns: { key, label, align?, numeric?, monospace?, wrap?, width?, sortable?,
  tooltip?, formatter?, searchable?, hidden?, hideable? }. Numeric cells are right-aligned, monospace and
  tabular-nums; only `wrap` columns wrap. Sorting is uncontrolled (rows are
  sorted here) unless `sortKey` is passed, then the app owns the order and
  reacts to `sort`. The kit holds no text: caption/labels come from the app.

  View config, applied once here (#17562): rows -> filter (`search` over `searchable`
  columns, `filters` as column-key equality) -> sort -> page (`pageSize`, v-model:page).
  Select-all and its header state cover the filtered set (all pages of the current filter).
  Column visibility: `hidden` columns start off; `columnsMenuLabel` shows a menu to toggle every
  `hideable` one (v-model:visibleColumns to own it). Two empty states: no rows (`emptyTitle`,
  slot `empty`) and rows the filter removed (`noMatchesTitle`, slot `no-matches`).

  Details: pass the `detail` slot ({ row }) and `detailLabel` and every row starts with a button that
  opens it. The app owns which rows are open (`expandedKeys`, `toggle-detail`), because opening one
  usually loads something. A click on the row does the same; one on a control inside it does not.

  Slots: caption, controls, cell-<key> ({ row, value }), actions ({ row }), detail ({ row }),
  empty, loading, footer. Header tooltips reuse BaseTooltip and open downwards.
-->
<script setup lang="ts">
import { computed, ref, useSlots, warn, watch, watchEffect } from 'vue'
import BaseTooltip from './BaseTooltip.vue'
import EmptyState from './EmptyState.vue'
import BaseTableColumnsMenu from './BaseTableColumnsMenu.vue'
import type { SemanticVariant } from '../types/semantic'
import BasePagination, { type PaginationLabels } from './BasePagination.vue'
import { useTableSelection } from '../composables/useTableSelection'
import { sortRows, type SortOrder } from '../utils/tableSort'
import {
  cellText,
  clampPage,
  filterRows,
  pageCountOf,
  pageRows,
  shownColumnsOf,
  type TableFilters,
} from '../utils/tableView'

export type { SortOrder }
export type TableRow = Record<string, unknown>
export type TableRowKey = string | number
export type TableSize = 'compact' | 'comfortable'
/** A row's state, tinted from the status tokens (#19640). */
export type TableRowVariant = Extract<SemanticVariant, 'success' | 'warning' | 'error' | 'info'>

export interface BaseTableColumn {
  key: string
  label: string
  sortable?: boolean
  width?: string
  align?: 'left' | 'center' | 'right'
  /** Right-aligned, monospace, tabular-nums. */
  numeric?: boolean
  monospace?: boolean
  /** Message/description columns only; every other cell stays on one line. */
  wrap?: boolean
  /** Header tooltip text. */
  tooltip?: string
  formatter?: (value: unknown) => string
  /** `search` matches this column's displayed text. */
  searchable?: boolean
  /** Not shown until the user turns it on in the columns menu. */
  hidden?: boolean
  /** `false` keeps the column out of the menu, so it can never be hidden. */
  hideable?: boolean
}

const props = withDefaults(
  defineProps<{
    columns: BaseTableColumn[]
    rows: TableRow[]
    rowKey?: string
    /** Visible caption; also names the table for assistive tech. */
    caption?: string
    /** Accessible name when there is no caption. */
    ariaLabel?: string
    size?: TableSize
    zebra?: boolean
    loading?: boolean
    /** Announced while loading (sr-only status). */
    loadingLabel?: string
    emptyTitle?: string
    emptyDescription?: string
    /** Controlled sort: when set the app orders `rows` and handles `sort`. */
    sortKey?: string
    sortOrder?: SortOrder
    /** Requires `selectAllLabel` and `selectRowLabel`: a checkbox without a name is unusable by screen reader. */
    selectable?: boolean
    selectAllLabel?: string
    selectRowLabel?: (rowNumber: number) => string
    /** Header text of the `actions` slot column. */
    actionsLabel?: string
    /** Keys of the rows whose `detail` slot is open. */
    expandedKeys?: TableRowKey[]
    /** Names the button that opens a row; required with the `detail` slot. */
    detailLabel?: (row: TableRow) => string
    /** Per-row state, e.g. a denied audit entry -> 'error'; undefined leaves the row plain. */
    rowVariant?: (row: TableRow) => TableRowVariant | undefined
    /** Case-insensitive text matched against the `searchable` columns. */
    search?: string
    /** Column key -> wanted value (or any of an array); blank values are inactive. */
    filters?: TableFilters
    /** Shown when `search`/`filters` removed every row (rows exist, none match). */
    noMatchesTitle?: string
    noMatchesDescription?: string
    /** Rows per page; unset shows every row. */
    pageSize?: number
    /** Controlled page (1-based); pair with `update:page`. */
    page?: number
    paginationLabels?: PaginationLabels
    /** Names the pagination landmark. */
    paginationLabel?: string
    /** "Page 2 of 7" text, composed by the app. */
    paginationSummary?: (page: number, pageCount: number) => string
    /** Controlled visible column keys; pair with `update:visibleColumns`. */
    visibleColumns?: string[]
    /** Renders the columns menu, named by this text. */
    columnsMenuLabel?: string
  }>(),
  {
    rowKey: 'id',
    caption: undefined,
    ariaLabel: undefined,
    size: 'comfortable',
    zebra: false,
    loading: false,
    loadingLabel: undefined,
    emptyTitle: undefined,
    emptyDescription: undefined,
    sortKey: undefined,
    sortOrder: 'asc',
    selectable: false,
    selectAllLabel: undefined,
    selectRowLabel: undefined,
    actionsLabel: undefined,
    expandedKeys: () => [],
    detailLabel: undefined,
    rowVariant: undefined,
    search: undefined,
    filters: undefined,
    noMatchesTitle: undefined,
    noMatchesDescription: undefined,
    pageSize: undefined,
    page: undefined,
    paginationLabels: undefined,
    paginationLabel: undefined,
    paginationSummary: undefined,
    visibleColumns: undefined,
    columnsMenuLabel: undefined,
  },
)

const emit = defineEmits<{
  sort: [key: string, order: SortOrder]
  'selection-change': [keys: TableRowKey[]]
  'toggle-detail': [key: TableRowKey, row: TableRow]
  'update:page': [page: number]
  'update:visibleColumns': [keys: string[]]
}>()

const slots = useSlots()
const localKey = ref('')
const localOrder = ref<SortOrder>('asc')

const controlled = computed(() => props.sortKey !== undefined)
const activeKey = computed(() => (controlled.value ? props.sortKey : localKey.value))
const activeOrder = computed(() => (controlled.value ? props.sortOrder : localOrder.value))
const localPage = ref(1)
// Explicit show/hide choices only; other columns follow `hidden`, so a column added after mount appears.
const toggled = ref<Map<string, boolean>>(new Map())

const shownColumns = computed(() => shownColumnsOf(props.columns, props.visibleColumns, toggled.value))
const menuItems = computed(() =>
  props.columns
    .filter((c) => c.hideable !== false)
    .map((c) => ({ key: c.key, label: c.label, shown: shownColumns.value.some((s) => s.key === c.key) })),
)
const filteredRows = computed(() => filterRows(props.rows, props.columns, props.search, props.filters))
const sortedRows = computed(() =>
  controlled.value || !activeKey.value
    ? filteredRows.value
    : sortRows(filteredRows.value, activeKey.value, activeOrder.value),
)
// Sliced only when the pager renders, or rows past page 1 would be unreachable.
const paged = computed(() => !!props.pageSize && props.pageSize > 0 && !!props.paginationLabels && !!props.paginationLabel)
const effectiveSize = computed(() => (paged.value ? props.pageSize : undefined))
const pageCount = computed(() => pageCountOf(sortedRows.value.length, effectiveSize.value))
const activePage = computed(() => clampPage(props.page ?? localPage.value, pageCount.value))
const shownRows = computed(() => pageRows(sortedRows.value, activePage.value, effectiveSize.value))
const { selected, allSelected, rowKeyOf, toggleRow, toggleAll } = useTableSelection(
  () => props.rows,
  () => filteredRows.value,
  () => props.rowKey,
  (keys) => emit('selection-change', keys),
)
const noMatches = computed(() => props.rows.length > 0 && filteredRows.value.length === 0)
const colspan = computed(() => shownColumns.value.length + (props.selectable ? 1 : 0) + (slots.detail ? 1 : 0) + (slots.actions ? 1 : 0))

function ariaSortOf(col: BaseTableColumn): 'ascending' | 'descending' | 'none' | undefined {
  if (!col.sortable) return undefined
  if (activeKey.value !== col.key) return 'none'
  return activeOrder.value === 'asc' ? 'ascending' : 'descending'
}

function rowClasses(row: TableRow, index: number): Record<string, boolean> {
  const variant = props.rowVariant?.(row)
  return {
    'aui-table__row--zebra': props.zebra && index % 2 === 1,
    [`aui-table__row--${variant}`]: variant !== undefined,
    'aui-table__row--selected': selected.value.has(rowKeyOf(row)),
  }
}

const isOpen = (row: TableRow): boolean => props.expandedKeys.includes(rowKeyOf(row))

function onRowClick(event: MouseEvent, row: TableRow): void {
  if (!slots.detail || (event.target as Element).closest('a, button, input, select, textarea, label')) return
  emit('toggle-detail', rowKeyOf(row), row)
}

function arrowClasses(key: string): Record<string, boolean> {
  const on = activeKey.value === key
  return { 'aui-table__arrow--on': on, 'aui-table__arrow--asc': on && activeOrder.value === 'asc' }
}

function onSort(key: string): void {
  const order: SortOrder = activeKey.value === key && activeOrder.value === 'asc' ? 'desc' : 'asc'
  if (!controlled.value) {
    localKey.value = key
    localOrder.value = order
  }
  emit('sort', key, order)
}

function alignOf(col: BaseTableColumn): 'left' | 'center' | 'right' {
  return col.align ?? (col.numeric ? 'right' : 'left')
}

function cellClasses(col: BaseTableColumn): Record<string, boolean> {
  return {
    'aui-table__cell--numeric': !!col.numeric,
    'aui-table__cell--mono': !!col.monospace,
    'aui-table__cell--wrap': !!col.wrap,
    [`aui-table__cell--${alignOf(col)}`]: true,
  }
}

function formatCell(row: TableRow, col: BaseTableColumn): string {
  return cellText(row[col.key], col.formatter)
}

function setPage(next: number): void {
  localPage.value = next
  emit('update:page', next)
}

function toggleColumn(key: string): void {
  const was = shownColumns.value.some((c) => c.key === key)
  const next = shownColumns.value.map((c) => c.key).filter((k) => k !== key)
  toggled.value = new Map(toggled.value).set(key, !was)
  emit('update:visibleColumns', was ? next : [...next, key])
}

// A new search/filter starts from the first page, so the user is never left on a page that no longer exists.
// Watched by value, so an inline `filters` literal does not reset the page on every re-render.
watch(
  [() => props.search, () => JSON.stringify(props.filters ?? {})],
  () => {
    if (activePage.value !== 1 || localPage.value !== 1) setPage(1)
  },
)

watchEffect(() => {
  if (props.pageSize && !paged.value) {
    warn('BaseTable: `pageSize` needs `paginationLabels` and `paginationLabel`; without the pager every row is shown.')
  }
  if (slots.detail && !props.detailLabel) {
    warn('BaseTable: the `detail` slot needs `detailLabel`, or the button that opens a row has no accessible name.')
  }
  if (props.selectable && (!props.selectAllLabel || !props.selectRowLabel)) {
    warn('BaseTable: `selectable` needs `selectAllLabel` and `selectRowLabel`, or its checkboxes have no accessible name.')
  }
})
</script>

<template>
  <div data-slot="table" class="aui-table" :class="`aui-table--${size}`">
    <div v-if="$slots.controls" data-slot="table-controls" class="aui-table__controls"><slot name="controls" /></div>
    <div v-if="columnsMenuLabel && menuItems.length" data-slot="table-tools" class="aui-table__tools">
      <BaseTableColumnsMenu :label="columnsMenuLabel" :items="menuItems" @toggle="toggleColumn" />
    </div>
    <div v-if="loading && loadingLabel" data-slot="table-sr" class="aui-table__sr" role="status">{{ loadingLabel }}</div>
    <div data-slot="table-scroll" class="aui-table__scroll">
      <table data-slot="table-grid" class="aui-table__table" :aria-label="caption ? undefined : ariaLabel" :aria-busy="loading">
        <caption v-if="$slots.caption || caption" data-slot="table-caption" class="aui-table__caption">
          <slot name="caption">{{ caption }}</slot>
        </caption>
        <thead>
          <tr>
            <th v-if="selectable" scope="col" data-slot="table-check" class="aui-table__check">
              <input
                type="checkbox"
                data-slot="table-checkbox" class="aui-table__checkbox"
                :checked="allSelected"
                :aria-label="selectAllLabel"
                @change="toggleAll"
              />
            </th>
            <td v-if="$slots.detail" data-slot="table-check" class="aui-table__check" />
            <th
              v-for="col in shownColumns"
              :key="col.key"
              scope="col"
              data-slot="table-head-cell"
              class="aui-table__th"
              :class="cellClasses(col)"
              :style="{ width: col.width }"
              :aria-sort="ariaSortOf(col)"
            >
              <BaseTooltip v-if="col.tooltip" :text="col.tooltip" placement="bottom">
                <template #default="{ describedby }">
                  <button
                    v-if="col.sortable"
                    type="button"
                    data-slot="table-sort" class="aui-table__sort"
                    :aria-describedby="describedby"
                    @click="onSort(col.key)"
                  >
                    {{ col.label }}
                    <span data-slot="table-arrow" class="aui-table__arrow" :class="arrowClasses(col.key)" aria-hidden="true" />
                  </button>
                  <span v-else tabindex="0" :aria-describedby="describedby">{{ col.label }}</span>
                </template>
              </BaseTooltip>
              <button v-else-if="col.sortable" type="button" data-slot="table-sort" class="aui-table__sort" @click="onSort(col.key)">
                {{ col.label }}
                <span data-slot="table-arrow" class="aui-table__arrow" :class="arrowClasses(col.key)" aria-hidden="true" />
              </button>
              <template v-else>{{ col.label }}</template>
            </th>
            <th v-if="$slots.actions" scope="col" data-slot="table-head-cell" class="aui-table__th aui-table__cell--right">{{ actionsLabel }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="loading">
            <td :colspan="colspan" data-slot="table-state" class="aui-table__state">
              <slot name="loading">{{ loadingLabel }}</slot>
            </td>
          </tr>
          <tr v-else-if="shownRows.length === 0">
            <td :colspan="colspan" data-slot="table-state" class="aui-table__state">
              <slot v-if="noMatches" name="no-matches">
                <EmptyState :title="noMatchesTitle ?? emptyTitle" :description="noMatchesDescription ?? emptyDescription" />
              </slot>
              <slot v-else name="empty">
                <EmptyState :title="emptyTitle" :description="emptyDescription" />
              </slot>
            </td>
          </tr>
          <template v-else>
            <template v-for="(row, index) in shownRows" :key="rowKeyOf(row)">
              <tr data-slot="table-row" class="aui-table__row" :class="rowClasses(row, index)" @click="onRowClick($event, row)">
                <td v-if="selectable" data-slot="table-check" class="aui-table__check">
                  <input
                    type="checkbox"
                    data-slot="table-checkbox" class="aui-table__checkbox"
                    :checked="selected.has(rowKeyOf(row))"
                    :aria-label="selectRowLabel?.(index + 1)"
                    @change="toggleRow(rowKeyOf(row))"
                  />
                </td>
                <td v-if="$slots.detail" data-slot="table-check" class="aui-table__check">
                  <button
                    type="button"
                    data-slot="table-toggle" class="aui-table__toggle"
                    :aria-expanded="isOpen(row)"
                    :aria-label="detailLabel?.(row)"
                    @click="emit('toggle-detail', rowKeyOf(row), row)"
                  >
                    <span data-slot="table-arrow" class="aui-table__arrow aui-table__arrow--on" :class="{ 'aui-table__arrow--closed': !isOpen(row) }" aria-hidden="true" />
                  </button>
                </td>
                <td v-for="col in shownColumns" :key="col.key" data-slot="table-cell" class="aui-table__cell" :class="cellClasses(col)">
                  <slot :name="`cell-${col.key}`" :row="row" :value="row[col.key]">{{ formatCell(row, col) }}</slot>
                </td>
                <td v-if="$slots.actions" data-slot="table-cell" class="aui-table__cell aui-table__cell--right">
                  <slot name="actions" :row="row" />
                </td>
              </tr>
              <tr v-if="$slots.detail && isOpen(row)">
                <td :colspan="colspan" data-slot="table-detail" class="aui-table__detail"><slot name="detail" :row="row" /></td>
              </tr>
            </template>
          </template>
        </tbody>
      </table>
    </div>
    <div v-if="paged || $slots.footer" data-slot="table-footer" class="aui-table__footer">
      <BasePagination
        v-if="paged"
        :page="activePage"
        :total-pages="pageCount"
        :labels="paginationLabels!"
        :label="paginationLabel!"
        @update:page="setPage"
      >
        <template #summary>{{ paginationSummary?.(activePage, pageCount) }}</template>
      </BasePagination>
      <slot name="footer" />
    </div>
  </div>
</template>

<style scoped>
[data-slot="table"] {
  display: flex;
  flex-direction: column;
  width: 100%;
  font-family: var(--aui-font-sans);
  font-size: var(--aui-table-font-size);
  color: var(--aui-color-text);
  background: var(--aui-color-surface);
  border: var(--aui-table-border);
  border-radius: var(--aui-radius-md);
}

[data-slot="table-controls"],
[data-slot="table-tools"],
[data-slot="table-footer"] {
  padding: var(--aui-space-3) var(--aui-space-4);
}

[data-slot="table-controls"],
[data-slot="table-tools"] { border-bottom: var(--aui-table-border); }

[data-slot="table-tools"] {
  display: flex;
  justify-content: flex-end;
}

[data-slot="table-footer"] { border-top: var(--aui-table-border); }

[data-slot="table-sr"] {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}

[data-slot="table-scroll"] {
  overflow-x: auto;
  width: 100%;
}

[data-slot="table-grid"] {
  width: 100%;
  min-width: max-content;
  border-collapse: collapse;
  font-variant-numeric: var(--aui-table-num);
}

[data-slot="table-caption"] {
  padding: var(--aui-space-3) var(--aui-table-cell-px);
  text-align: start;
  font-weight: var(--aui-font-weight-semibold);
  color: var(--aui-color-text);
}

[data-slot="table-head-cell"] {
  height: var(--aui-table-head-h);
  padding: 0 var(--aui-table-cell-px);
  background: var(--aui-table-head-bg);
  color: var(--aui-table-head-fg);
  font: var(--aui-table-head-font);
  text-transform: var(--aui-table-head-case);
  letter-spacing: var(--aui-table-head-ls);
  border-bottom: var(--aui-table-head-border);
  white-space: nowrap;
}

[data-slot="table-check"] {
  width: var(--aui-table-check-w);
  padding: 0 var(--aui-table-cell-px);
  background: var(--aui-table-head-bg);
}

tbody [data-slot="table-check"] { background: transparent; border-bottom: var(--aui-table-border); }

[data-slot="table-cell"] {
  height: var(--aui-table-row-h);
  padding: var(--aui-table-cell-py) var(--aui-table-cell-px);
  min-width: var(--aui-table-min-col);
  border-bottom: var(--aui-table-border);
  white-space: nowrap;
}

.aui-table--compact [data-slot="table-cell"] { height: auto; }

.aui-table__cell--wrap {
  white-space: normal;
  overflow-wrap: anywhere;
}

/* `left` and `right` are the reading start and end, so a table follows the text direction (#14779). */
.aui-table__cell--left { text-align: start; }
.aui-table__cell--center { text-align: center; }
.aui-table__cell--right { text-align: end; }
/* Digits line up on the right in every language. */
.aui-table__cell--numeric.aui-table__cell--right { text-align: right; }

.aui-table__cell--numeric,
.aui-table__cell--mono { font-family: var(--aui-font-mono); }

.aui-table__cell--numeric { font-variant-numeric: var(--aui-table-num); }

/* Zebra first, so hover and selection (same specificity, later) win over it. */
.aui-table__row--zebra { background: var(--aui-table-zebra-bg); }
/* Row state (#19640): a light mix of the status colour, so it reads in both themes; hover and selection still win. */
.aui-table__row--success { background: color-mix(in srgb, var(--aui-color-success) var(--aui-table-row-tint), transparent); }
.aui-table__row--warning { background: color-mix(in srgb, var(--aui-color-warning) var(--aui-table-row-tint), transparent); }
.aui-table__row--error { background: color-mix(in srgb, var(--aui-color-error) var(--aui-table-row-tint), transparent); }
.aui-table__row--info { background: color-mix(in srgb, var(--aui-color-info) var(--aui-table-row-tint), transparent); }
[data-slot="table-row"]:hover { background: var(--aui-table-row-hover); }
.aui-table__row--selected { background: var(--aui-table-row-selected); }
.aui-table__row--selected > :first-child { border-inline-start: var(--aui-table-row-selected-edge); }

[data-slot="table-state"] { padding: var(--aui-space-4); text-align: center; }

[data-slot="table-sort"] {
  display: inline-flex;
  align-items: center;
  gap: var(--aui-space-1);
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  letter-spacing: inherit;
  text-transform: inherit;
  cursor: pointer;
}

/* 24px, the smallest pointer target WCAG 2.2 allows (2.5.8). */
[data-slot="table-toggle"] {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  cursor: pointer;
}

[data-slot="table-detail"] {
  padding: var(--aui-space-4);
  border-bottom: var(--aui-table-border);
}

[data-slot="table-sort"]:focus-visible,
[data-slot="table-toggle"]:focus-visible,
[data-slot="table-head-cell"] span[tabindex]:focus-visible,
[data-slot="table-checkbox"]:focus-visible {
  outline: var(--aui-focus-ring-width) solid var(--aui-color-focus-ring);
  outline-offset: 2px;
}

[data-slot="table-arrow"] {
  display: inline-block;
  width: 0;
  height: 0;
  border-left: 4px solid transparent;
  border-right: 4px solid transparent;
  border-top: 5px solid currentColor;
  opacity: 0.35;
}

.aui-table__arrow--on { opacity: 1; }
.aui-table__arrow--asc { transform: rotate(180deg); }
.aui-table__arrow--closed { transform: rotate(-90deg); }
[dir='rtl'] .aui-table__arrow--closed { transform: rotate(90deg); }

@media (prefers-reduced-motion: no-preference) {
  [data-slot="table-arrow"] { transition: transform var(--aui-transition-fast); }
}
</style>
