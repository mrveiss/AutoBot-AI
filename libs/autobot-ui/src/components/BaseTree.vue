<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BaseTree — an expandable tree with the WAI-ARIA tree keyboard model (#14780).

  Replaces the hand-rolled trees the audit on #14780 counted (8 implementations, none with arrow
  keys). Roles tree / treeitem / group with aria-level, aria-expanded and aria-selected, and a
  roving tabindex: one item is in the tab order, the arrows move within the tree.

    props   : items, label (names the tree), getKey / getLabel / getChildren / getDisabled (accessors;
              default to item.id / item.label / item.children / item.disabled), getName (optional,
              below). A disabled item
              carries aria-disabled, is skipped by the arrows, Home and End, and cannot be chosen
    models  : v-model:expanded (Set of keys), v-model:selected (key or null)
    emits   : activate (an item was chosen by click, Enter or Space)
    slots   : node (whole row), label, icon, actions (all with { item, level, label, expanded,
              selected, hasChildren }), empty
    tokens  : --aui-tree-indent (per-level indent, default --aui-space-4)
    keys    : Up/Down move, Right opens or enters the first child, Left closes or goes to the
              parent, Home/End jump, Enter/Space select and activate; with Alt, Ctrl or Meta held
              the key is left to the browser
    names   : a treeitem is named by what its row shows. Where rows hold buttons, getName gives the
              name instead (aria-label), so the buttons' names are not read as the row's; for an
              item it returns nothing for, the content names the row

  The kit ships no user-facing text: `label` and the empty slot come from the app. Deferred:
  checkbox multi-select, lazy children, type-ahead, drag and virtualisation.
-->
<script setup lang="ts" generic="T">
import { computed, nextTick, ref } from 'vue'
import BaseTreeItem from './BaseTreeItem.vue'
import type { TreeContext, TreeNodeScope } from './BaseTreeItem.vue'

interface VisibleRow {
  key: string
  item: T
  parent: string | null
  hasChildren: boolean
  open: boolean
  disabled: boolean
}

const props = withDefaults(
  defineProps<{
    items: T[]
    label: string
    getKey?: (item: T) => string
    getLabel?: (item: T) => string
    getChildren?: (item: T) => T[] | undefined
    getDisabled?: (item: T) => boolean
    getName?: (item: T) => string | undefined
  }>(),
  {
    getKey: (item: unknown) => (item as { id: string }).id,
    getLabel: (item: unknown) => (item as { label: string }).label,
    getChildren: (item: unknown) => (item as { children?: T[] }).children,
    getDisabled: (item: unknown) => !!(item as { disabled?: boolean }).disabled,
  },
)

const expanded = defineModel<Set<string>>('expanded', { default: () => new Set<string>() })
const selected = defineModel<string | null>('selected', { default: null })
const emit = defineEmits<{ activate: [item: T] }>()

// Declared so consumers get a typed node scope; forwarded to BaseTreeItem one named slot at a time.
defineSlots<{
  node?: (scope: TreeNodeScope<T>) => unknown
  icon?: (scope: TreeNodeScope<T>) => unknown
  label?: (scope: TreeNodeScope<T>) => unknown
  actions?: (scope: TreeNodeScope<T>) => unknown
  empty?: () => unknown
}>()

const root = ref<HTMLElement | null>(null)
const focusKey = ref<string | null>(null)

function collect(items: T[], parent: string | null, out: VisibleRow[]): VisibleRow[] {
  for (const item of items) {
    const key = props.getKey(item)
    const kids = props.getChildren(item) ?? []
    const open = kids.length > 0 && expanded.value.has(key)
    const disabled = props.getDisabled(item)
    out.push({ key, item, parent, hasChildren: kids.length > 0, open, disabled })
    if (open) collect(kids, key, out)
  }
  return out
}

const visible = computed(() => collect(props.items, null, []))

const tabKey = computed<string | null>(() => {
  const keys = visible.value.filter((row) => !row.disabled).map((row) => row.key)
  if (focusKey.value !== null && keys.includes(focusKey.value)) return focusKey.value
  if (selected.value !== null && keys.includes(selected.value)) return selected.value
  return keys[0] ?? null
})

function isDescendant(ancestor: string, key: string): boolean {
  const parents = new Map(visible.value.map((row) => [row.key, row.parent]))
  for (let p = parents.get(key) ?? null; p !== null; p = parents.get(p) ?? null) if (p === ancestor) return true
  return false
}

function setOpen(key: string, open: boolean): void {
  // Collapsing over the focused item would drop the tab stop: it moves to the item that closed.
  if (!open && focusKey.value !== null && isDescendant(key, focusKey.value)) focusKey.value = key
  const next = new Set(expanded.value)
  if (open) next.add(key)
  else next.delete(key)
  expanded.value = next
}

function choose(item: T): void {
  if (props.getDisabled(item)) return
  const key = props.getKey(item)
  focusKey.value = key
  selected.value = key
  emit('activate', item)
}

const ctx = computed<TreeContext<T>>(() => ({
  getKey: props.getKey,
  getLabel: props.getLabel,
  getName: props.getName,
  getChildren: props.getChildren,
  isExpanded: (key) => expanded.value.has(key),
  isSelected: (key) => selected.value === key,
  isDisabled: props.getDisabled,
  tabKey: tabKey.value,
  toggle: (key) => setOpen(key, !expanded.value.has(key)),
  choose,
}))

function moveTo(key: string | undefined): void {
  if (key === undefined) return
  focusKey.value = key
  void nextTick(() => {
    const nodes = root.value?.querySelectorAll<HTMLElement>('[data-tree-key]') ?? []
    for (const node of nodes) if (node.dataset.treeKey === key) node.focus()
  })
}

function onFocusin(event: FocusEvent): void {
  const target = event.target as HTMLElement
  const usable = target.getAttribute('role') === 'treeitem' && target.getAttribute('aria-disabled') !== 'true'
  if (usable) focusKey.value = target.dataset.treeKey ?? null
}

// The nearest ancestor that can take focus; a disabled parent is passed over, none at the top does nothing.
function enabledAncestor(row: VisibleRow): string | undefined {
  const rows = new Map(visible.value.map((r) => [r.key, r]))
  for (let p = row.parent; p !== null; p = rows.get(p)?.parent ?? null) if (!rows.get(p)?.disabled) return p
  return undefined
}

function horizontal(row: VisibleRow, forward: boolean): void {
  if (forward) {
    if (!row.hasChildren) return
    if (!row.open) setOpen(row.key, true)
    else moveTo(visible.value.find((r) => r.parent === row.key && !r.disabled)?.key)
  } else if (row.open) setOpen(row.key, false)
  else moveTo(enabledAncestor(row))
}

// The nearest enabled row from `from` in direction `step`; disabled rows are skipped, not stopped on.
function enabledFrom(from: number, step: 1 | -1): string | undefined {
  const rows = visible.value
  for (let i = from; i >= 0 && i < rows.length; i += step) if (!rows[i].disabled) return rows[i].key
  return undefined
}

function navigate(key: string, row: VisibleRow, index: number): boolean {
  const last = visible.value.length - 1
  if (key === 'ArrowDown') moveTo(enabledFrom(index + 1, 1))
  else if (key === 'ArrowUp') moveTo(enabledFrom(index - 1, -1))
  else if (key === 'Home') moveTo(enabledFrom(0, 1))
  else if (key === 'End') moveTo(enabledFrom(last, -1))
  else if (key === 'ArrowRight' || key === 'ArrowLeft') horizontal(row, key === 'ArrowRight')
  else if (key === 'Enter' || key === ' ') choose(row.item)
  else return false
  return true
}

function onKeydown(event: KeyboardEvent): void {
  const target = event.target as HTMLElement
  if (target.getAttribute('role') !== 'treeitem') return // a control inside a slot keeps its own keys
  if (event.altKey || event.ctrlKey || event.metaKey) return // browser and system shortcuts stay theirs
  const index = visible.value.findIndex((row) => row.key === target.dataset.treeKey)
  if (index < 0) return
  if (navigate(event.key, visible.value[index], index)) event.preventDefault()
}
</script>

<template>
  <ul
    v-if="items.length"
    ref="root"
    class="aui-tree"
    role="tree"
    :aria-label="label"
    @keydown="onKeydown"
    @focusin="onFocusin"
  >
    <BaseTreeItem v-for="item in items" :key="getKey(item)" :item="item" :level="1" :ctx="ctx">
      <template v-if="$slots.node" #node="s"><slot name="node" v-bind="s" /></template>
      <template v-if="$slots.icon" #icon="s"><slot name="icon" v-bind="s" /></template>
      <template v-if="$slots.label" #label="s"><slot name="label" v-bind="s" /></template>
      <template v-if="$slots.actions" #actions="s"><slot name="actions" v-bind="s" /></template>
    </BaseTreeItem>
  </ul>
  <div v-else class="aui-tree__empty"><slot name="empty" /></div>
</template>

<style scoped>
.aui-tree {
  margin: 0;
  padding: 0;
  font-family: var(--aui-font-sans);
}

.aui-tree__empty {
  padding: var(--aui-space-4);
  color: var(--aui-color-text-muted);
  font-size: var(--aui-text-sm);
  text-align: center;
}
</style>
