<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  The tab bar of one analysed project (#3436). Each tab is a link to a child route, so a tab can be
  bookmarked; the parent renders the route's view below the bar. It has the look of the kit's
  underlined BaseTabs, which hold panels and no links.
-->
<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import Icon from '@/components/ui/Icon.vue'
import type { ShownProjectSubTab } from '@/composables/analytics/useProjectSubTabs'

const props = defineProps<{ sourceId: string; tabs: ShownProjectSubTab[] }>()
const { t } = useI18n()

const target = (path: string): string => [`/analytics/codebase/${props.sourceId}`, path].filter(Boolean).join('/')
</script>

<template>
  <nav class="flex gap-1 overflow-x-auto border-b border-autobot-border" :aria-label="t('analytics.codebase.tabs.ariaLabel')">
    <RouterLink
      v-for="tab in tabs"
      :key="tab.path"
      :to="target(tab.path)"
      class="-mb-px flex items-center gap-2 whitespace-nowrap border-b-2 px-4 py-2 text-sm font-medium no-underline"
      :class="tab.active ? 'border-autobot-primary text-autobot-primary' : 'border-transparent text-autobot-text-secondary hover:text-autobot-text-primary'"
      :aria-current="tab.active ? 'page' : undefined"
    >
      <Icon :name="tab.icon" size="sm" />
      <span>{{ t(tab.labelKey) }}</span>
    </RouterLink>
  </nav>
</template>
