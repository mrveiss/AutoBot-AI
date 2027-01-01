<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * PostSyncActionBadges - Post-sync action badges per node (Issue #1243)
 *
 * Renders categorised badges (schema, build, install, restart) with
 * click-to-execute support. Used in the per-node orchestration view
 * to show what needs to happen after code sync.
 *
 * THE ORDER IS THE SERVER'S AND IS EXECUTABLE TOP TO BOTTOM. `get_node_actions`
 * returns installs, then schema, then builds, then restarts, with every systemd
 * unit scheduled at most once (`api/_post_sync_plan.py`). It used to return
 * them role-major, which put a restart before the install it depends on and
 * listed a shared unit twice.
 *
 * So this component must NOT sort, filter or group them: the sequence carries
 * meaning, and a second ordering policy here would be a second place to get it
 * wrong. It numbers them instead, because a flat row of badges gives a reader
 * no reason to think left-to-right is anything but arbitrary -- which is the
 * complaint that prompted the change.
 */

import type { PostSyncAction } from '@/composables/useRoles'
import { ownValue } from '@autobot/ui'

interface Props {
  actions: PostSyncAction[]
  executingAction: {
    roleName: string
    category: string
  } | null
}

defineProps<Props>()

const emit = defineEmits<{
  execute: [action: PostSyncAction]
}>()

const CATEGORY_STYLES: Record<
  string,
  { bg: string; text: string; icon: string; hoverBg: string }
> = {
  schema: {
    bg: 'bg-autobot-illus-2-tint',
    text: 'text-autobot-text-primary',
    icon: 'M4 7c0-1.657 3.582-3 8-3s8 1.343 8 3M4 7v5c0 1.657 3.582 3 8 3s8-1.343 8-3V7M4 7c0 1.657 3.582 3 8 3s8-1.343 8-3m-16 5v5c0 1.657 3.582 3 8 3s8-1.343 8-3v-5',
    hoverBg: 'hover:bg-autobot-illus-2-tint',
  },
  build: {
    bg: 'bg-autobot-pill-warn-bg',
    text: 'text-autobot-pill-warn-fg',
    icon: 'M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z',
    hoverBg: 'hover:bg-autobot-pill-warn-bg',
  },
  install: {
    bg: 'bg-autobot-pill-info-bg',
    text: 'text-autobot-text-primary',
    icon: 'M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4',
    hoverBg: 'hover:bg-autobot-info-bg',
  },
  restart: {
    bg: 'bg-autobot-pill-warn-bg',
    text: 'text-autobot-pill-warn-fg',
    icon: 'M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15',
    hoverBg: 'hover:bg-autobot-pill-warn-bg',
  },
}

function getStyle(category: string) {
  return ownValue(CATEGORY_STYLES, category, {
      bg: 'bg-autobot-bg-tertiary',
      text: 'text-autobot-text-secondary',
      icon: '',
      hoverBg: 'hover:bg-autobot-bg-active',
    })
}

function isExecuting(
  action: PostSyncAction,
  active: Props['executingAction'],
): boolean {
  if (!active) return false
  return (
    active.roleName === action.role_name &&
    active.category === action.category
  )
}
</script>

<template>
  <div
    v-if="actions.length > 0"
    class="px-4 py-2 bg-autobot-bg-secondary border-b border-autobot-border-subtle flex flex-wrap items-center gap-1.5"
  >
    <span class="text-xs font-medium text-autobot-text-tertiary mr-1">
      {{ $t('orchestration.postSyncActionBadges.postSync') }}
    </span>
    <button
      v-for="(action, index) in actions"
      :key="`${action.role_name}-${action.category}`"
      @click.stop="emit('execute', action)"
      :disabled="executingAction !== null"
      :title="action.command || action.label"
      :class="[
        'inline-flex items-center gap-1 px-2 py-0.5 rounded-sm text-xs font-medium transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
        getStyle(action.category).bg,
        getStyle(action.category).text,
        getStyle(action.category).hoverBg,
      ]"
    >
      <!-- Step number: the list is a sequence and a flat row of badges does not
           say so. A numeral rather than a word, so this adds no string to
           translate in eleven locales. It sits BEFORE the v-if/v-else pair --
           putting it between them silently breaks the pairing, since Vue
           requires those branches to be adjacent siblings. -->
      <span class="tabular-nums opacity-70">{{ index + 1 }}</span>
      <!-- Spinner when executing -->
      <svg
        v-if="isExecuting(action, executingAction)"
        class="w-3 h-3 animate-spin"
        fill="none"
        viewBox="0 0 24 24"
      >
        <circle
          class="opacity-25"
          cx="12"
          cy="12"
          r="10"
          stroke="currentColor"
          stroke-width="4"
        />
        <path
          class="opacity-75"
          fill="currentColor"
          d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"
        />
      </svg>
      <!-- Category icon -->
      <svg
        v-else
        class="w-3 h-3"
        fill="none"
        stroke="currentColor"
        viewBox="0 0 24 24"
      >
        <path
          stroke-linecap="round"
          stroke-linejoin="round"
          stroke-width="2"
          :d="getStyle(action.category).icon"
        />
      </svg>
      {{ action.label }}
    </button>
  </div>
</template>
