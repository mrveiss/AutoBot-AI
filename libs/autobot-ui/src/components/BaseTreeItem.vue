<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BaseTreeItem — one row of BaseTree and, recursively, its children (#14780). Internal: use
  BaseTree. It owns no state; BaseTree passes a `ctx` (accessors, expanded/selected lookups, the
  roving-tabindex key and the toggle/choose callbacks) and every slot is forwarded down the levels.
-->
<script lang="ts">
export interface TreeItem {
  id: string
  label: string
  children?: TreeItem[]
}

/** What the `node`, `label`, `icon` and `actions` slots receive for one item. */
export interface TreeNodeScope<T> {
  item: T
  level: number
  label: string
  expanded: boolean
  selected: boolean
  hasChildren: boolean
}

export interface TreeContext<T> {
  getKey: (item: T) => string
  getLabel: (item: T) => string
  getName?: (item: T) => string | undefined
  getChildren: (item: T) => T[] | undefined
  isExpanded: (key: string) => boolean
  isSelected: (key: string) => boolean
  isDisabled: (item: T) => boolean
  tabKey: string | null
  toggle: (key: string) => void
  choose: (item: T) => void
}
</script>

<script setup lang="ts" generic="T">
import { computed } from 'vue'
import { FOCUSABLE_SELECTOR } from '../composables/useFocusTrap'

defineOptions({ name: 'BaseTreeItem' })

const props = defineProps<{ item: T; level: number; ctx: TreeContext<T> }>()

// Declared, not inferred: the template renders BaseTreeItem itself, so inferring its slots is circular (TS7022).
defineSlots<{
  node?: (scope: TreeNodeScope<T>) => unknown
  icon?: (scope: TreeNodeScope<T>) => unknown
  label?: (scope: TreeNodeScope<T>) => unknown
  actions?: (scope: TreeNodeScope<T>) => unknown
}>()

const key = computed(() => props.ctx.getKey(props.item))
const kids = computed(() => props.ctx.getChildren(props.item) ?? [])
const hasChildren = computed(() => kids.value.length > 0)
const open = computed(() => hasChildren.value && props.ctx.isExpanded(key.value))
const selected = computed(() => props.ctx.isSelected(key.value))
const disabled = computed(() => props.ctx.isDisabled(props.item))

const scope = computed<TreeNodeScope<T>>(() => ({
  item: props.item,
  level: props.level,
  label: props.ctx.getLabel(props.item),
  expanded: open.value,
  selected: selected.value,
  hasChildren: hasChildren.value,
}))

// A click on a control inside a slot (an action button, a link) is that control's, not the row's.
function onRowClick(event: MouseEvent): void {
  const control = (event.target as Element).closest(FOCUSABLE_SELECTOR)
  if (control && (event.currentTarget as Element).contains(control)) return
  props.ctx.choose(props.item)
}

const rowIndent = computed(
  () => `calc(${props.level - 1} * var(--aui-tree-indent, var(--aui-space-4)) + var(--aui-space-2))`,
)
</script>

<template>
  <li
    class="aui-tree__item"
    role="treeitem"
    :data-tree-key="key"
    :aria-label="ctx.getName?.(item) || undefined"
    :aria-level="level"
    :aria-expanded="hasChildren ? open : undefined"
    :aria-selected="selected"
    :aria-disabled="disabled || undefined"
    :tabindex="ctx.tabKey === key ? 0 : -1"
  >
    <div
      class="aui-tree__row"
      :class="{ 'aui-tree__row--selected': selected, 'aui-tree__row--disabled': disabled }"
      :style="{ paddingInlineStart: rowIndent }"
      @click="onRowClick"
    >
      <span
        v-if="hasChildren"
        class="aui-tree__chevron"
        :class="{ 'aui-tree__chevron--open': open }"
        aria-hidden="true"
        @click.stop="ctx.toggle(key)"
      />
      <span v-else class="aui-tree__chevron aui-tree__chevron--leaf" aria-hidden="true" />
      <slot name="node" v-bind="scope">
        <span v-if="$slots.icon" class="aui-tree__icon"><slot name="icon" v-bind="scope" /></span>
        <span class="aui-tree__label"><slot name="label" v-bind="scope">{{ scope.label }}</slot></span>
        <span v-if="$slots.actions" class="aui-tree__actions"><slot name="actions" v-bind="scope" /></span>
      </slot>
    </div>
    <ul v-if="open" class="aui-tree__group" role="group">
      <BaseTreeItem v-for="child in kids" :key="ctx.getKey(child)" :item="child" :level="level + 1" :ctx="ctx">
        <template v-if="$slots.node" #node="s"><slot name="node" v-bind="s" /></template>
        <template v-if="$slots.icon" #icon="s"><slot name="icon" v-bind="s" /></template>
        <template v-if="$slots.label" #label="s"><slot name="label" v-bind="s" /></template>
        <template v-if="$slots.actions" #actions="s"><slot name="actions" v-bind="s" /></template>
      </BaseTreeItem>
    </ul>
  </li>
</template>

<style scoped>
.aui-tree__item {
  list-style: none;
  outline: none;
}

.aui-tree__group {
  margin: 0;
  padding: 0;
}

.aui-tree__row {
  display: flex;
  align-items: center;
  gap: var(--aui-space-2);
  padding-block: var(--aui-space-1);
  padding-inline-end: var(--aui-space-2);
  border-radius: var(--aui-radius-md);
  color: var(--aui-color-text);
  font-size: var(--aui-text-sm);
  cursor: pointer;
}

.aui-tree__row:hover {
  background: var(--aui-color-surface-raised);
}

.aui-tree__row--disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.aui-tree__row--selected {
  background: var(--aui-color-surface-sunken);
}

.aui-tree__item:focus-visible > .aui-tree__row {
  outline: var(--aui-focus-ring-width) solid var(--aui-color-focus-ring);
}

.aui-tree__chevron {
  flex-shrink: 0;
  width: var(--aui-space-3);
  height: var(--aui-space-3);
  position: relative;
}

/* A 24px hit area around the smaller mark: a click on the pseudo-element is the chevron's. */
.aui-tree__chevron:not(.aui-tree__chevron--leaf)::after {
  content: '';
  position: absolute;
  inset: calc(50% - 12px);
}

.aui-tree__chevron:not(.aui-tree__chevron--leaf)::before {
  content: '';
  position: absolute;
  inset: 25% 25% 25% 35%;
  border-style: solid;
  border-color: var(--aui-color-text-muted);
  border-width: 2px 2px 0 0;
  transform: rotate(45deg);
  transition: transform var(--aui-transition-fast);
}

.aui-tree__chevron.aui-tree__chevron--open::before {
  transform: rotate(135deg);
}

/* A closed branch points towards the reading end, which is the left in RTL (#14779). */
[dir='rtl'] .aui-tree__chevron:not(.aui-tree__chevron--leaf)::before {
  inset: 25% 35% 25% 25%;
}

[dir='rtl'] .aui-tree__chevron:not(.aui-tree__chevron--leaf):not(.aui-tree__chevron--open)::before {
  transform: rotate(225deg);
}

.aui-tree__icon {
  display: inline-flex;
  flex-shrink: 0;
}

.aui-tree__label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.aui-tree__actions {
  display: inline-flex;
  flex-shrink: 0;
  gap: var(--aui-space-1);
}
</style>
