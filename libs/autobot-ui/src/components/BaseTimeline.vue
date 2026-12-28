<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  BaseTimeline — a vertical list of events on a rail (#14780).

  Replaces the hand-rolled vertical timelines the audit on #14780 counted. A real <ol>/<li> with a
  <time datetime> per entry; an entry's details open with a button carrying aria-expanded.

    props   : items ({ id, timestamp?, status? }; an item with no timestamp renders no <time>),
              label (names the list), formatTime (required:
              the app owns the locale), groupBy (optional heading key per item), labels
              ({ showDetails, hideDetails }, needed when the details slot is used)
    models  : v-model:expanded (Set of item ids whose details are open)
    slots   : item (the whole entry body; { item, open, toggle }), marker, time, title, body,
              details (collapsible), group-header, empty, footer
    status  : neutral | info | success | warning | danger (tints the marker). The tint is colour
              alone: adopters must give each status a text equivalent (a title, badge or marker text)
    tokens  : --aui-timeline-marker (marker diameter, default 0.75rem; set it on the component, the
              single root element receives every fallthrough attribute and style)

  The kit ships no user-facing text: label, labels and every string come from the app.
-->
<script lang="ts">
export type TimelineStatus = 'neutral' | 'info' | 'success' | 'warning' | 'danger'

export interface TimelineItem {
  id: string
  timestamp?: string | Date | null
  status?: TimelineStatus
}

export interface TimelineLabels {
  showDetails: string
  hideDetails: string
}
</script>

<script setup lang="ts" generic="T extends TimelineItem">
import { computed, useId } from 'vue'

type Row = { kind: 'group'; key: string } | { kind: 'item'; item: T }

const props = defineProps<{
  items: T[]
  label: string
  formatTime: (timestamp: string | Date) => string
  groupBy?: (item: T) => string
  labels?: TimelineLabels
}>()

const expanded = defineModel<Set<string>>('expanded', { default: () => new Set<string>() })
const uid = useId()

const rows = computed<Row[]>(() => {
  if (!props.groupBy) return props.items.map((item) => ({ kind: 'item', item }))
  const groups = new Map<string, T[]>()
  for (const item of props.items) {
    const key = props.groupBy(item)
    groups.set(key, [...(groups.get(key) ?? []), item])
  }
  return [...groups].flatMap(([key, list]) => [
    { kind: 'group', key } as Row,
    ...list.map((item): Row => ({ kind: 'item', item })),
  ])
})

const isOpen = (item: T): boolean => expanded.value.has(item.id)

function toggle(item: T): void {
  const next = new Set(expanded.value)
  if (!next.delete(item.id)) next.add(item.id)
  expanded.value = next
}

function isoOf(timestamp: string | Date): string {
  return timestamp instanceof Date ? timestamp.toISOString() : timestamp
}

// Ids may hold whitespace or punctuation; encode each unsafe character so aria-controls stays a valid,
// collision-free id token ('a b' and 'a_b' stay distinct).
const safeId = (id: string): string =>
  Array.from(id, (c) => (/[A-Za-z0-9-]/.test(c) ? c : `_${c.codePointAt(0)!.toString(16)}_`)).join('')

const panelId = (item: T): string => `${uid}-${safeId(item.id)}-details`

const rowKey = (row: Row): string => (row.kind === 'group' ? `g:${row.key}` : `i:${row.item.id}`)
</script>

<template>
  <div class="aui-timeline-root">
    <ol v-if="items.length" class="aui-timeline" :aria-label="label">
      <template v-for="row in rows" :key="rowKey(row)">
        <li v-if="row.kind === 'group'" class="aui-timeline__group">
          <slot name="group-header" :group="row.key">{{ row.key }}</slot>
        </li>
        <li v-else class="aui-timeline__item" :class="`aui-timeline__item--${row.item.status ?? 'neutral'}`">
          <span class="aui-timeline__marker">
            <slot name="marker" :item="row.item" :status="row.item.status ?? 'neutral'" />
          </span>
          <div class="aui-timeline__content">
            <slot name="item" :item="row.item" :open="isOpen(row.item)" :toggle="() => toggle(row.item)">
              <div class="aui-timeline__head">
                <span class="aui-timeline__title"><slot name="title" :item="row.item" /></span>
                <slot name="time" :item="row.item">
                  <time
                    v-if="row.item.timestamp"
                    class="aui-timeline__time"
                    :datetime="isoOf(row.item.timestamp)"
                  >
                    {{ formatTime(row.item.timestamp) }}
                  </time>
                </slot>
              </div>
              <div v-if="$slots.body" class="aui-timeline__body"><slot name="body" :item="row.item" /></div>
              <template v-if="$slots.details && labels">
                <button
                  type="button"
                  class="aui-timeline__toggle"
                  :aria-expanded="isOpen(row.item)"
                  :aria-controls="isOpen(row.item) ? panelId(row.item) : undefined"
                  @click="toggle(row.item)"
                >
                  {{ isOpen(row.item) ? labels.hideDetails : labels.showDetails }}
                </button>
                <div v-if="isOpen(row.item)" :id="panelId(row.item)" class="aui-timeline__details">
                  <slot name="details" :item="row.item" />
                </div>
              </template>
            </slot>
          </div>
        </li>
      </template>
    </ol>
    <div v-else class="aui-timeline__empty"><slot name="empty" /></div>
    <div v-if="$slots.footer" class="aui-timeline__footer"><slot name="footer" /></div>
  </div>
</template>

<style scoped>
.aui-timeline {
  --aui-timeline-tone: var(--aui-color-border-strong);
  margin: 0;
  padding: 0;
  list-style: none;
  font-family: var(--aui-font-sans);
}

.aui-timeline__group {
  padding: var(--aui-space-2) 0;
  color: var(--aui-color-text-muted);
  font-size: var(--aui-text-xs);
  font-weight: var(--aui-font-weight-semibold);
}

.aui-timeline__item {
  display: flex;
  gap: var(--aui-space-4);
  position: relative;
  padding-bottom: var(--aui-space-5, var(--aui-space-6));
}

.aui-timeline__item:not(:last-child)::before {
  content: '';
  position: absolute;
  inset-block: var(--aui-timeline-marker, 0.75rem) 0;
  inset-inline-start: calc(var(--aui-timeline-marker, 0.75rem) / 2 - 1px);
  width: 2px;
  background: var(--aui-color-border);
}

.aui-timeline__item--info { --aui-timeline-tone: var(--aui-color-info); }
.aui-timeline__item--success { --aui-timeline-tone: var(--aui-color-success); }
.aui-timeline__item--warning { --aui-timeline-tone: var(--aui-color-warning); }
.aui-timeline__item--danger { --aui-timeline-tone: var(--aui-color-error); }

.aui-timeline__marker {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  box-sizing: border-box;
  width: var(--aui-timeline-marker, 0.75rem);
  height: var(--aui-timeline-marker, 0.75rem);
  border-radius: var(--aui-radius-full);
  background: var(--aui-timeline-tone, var(--aui-color-border-strong));
  color: var(--aui-color-surface);
  position: relative;
}

.aui-timeline__content {
  flex: 1;
  min-width: 0;
  color: var(--aui-color-text);
  font-size: var(--aui-text-sm);
}

.aui-timeline__head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--aui-space-2);
}

.aui-timeline__title { font-weight: var(--aui-font-weight-medium); }

.aui-timeline__time {
  margin-inline-start: auto;
  color: var(--aui-color-text-muted);
  font-size: var(--aui-text-xs);
}

.aui-timeline__body { margin-top: var(--aui-space-1); }

.aui-timeline__toggle {
  margin-top: var(--aui-space-1);
  padding: 0;
  border: 0;
  background: none;
  color: var(--aui-color-primary);
  font: inherit;
  font-size: var(--aui-text-xs);
  cursor: pointer;
}

.aui-timeline__toggle:focus-visible {
  outline: var(--aui-focus-ring-width) solid var(--aui-color-focus-ring);
}

.aui-timeline__details { margin-top: var(--aui-space-2); }

.aui-timeline__empty,
.aui-timeline__footer {
  padding: var(--aui-space-3);
  color: var(--aui-color-text-muted);
  font-size: var(--aui-text-sm);
}
</style>
