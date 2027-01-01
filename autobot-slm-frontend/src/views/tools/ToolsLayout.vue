// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
/**
 * ToolsLayout - Layout wrapper for tools subsections
 *
 * Provides navigation tabs for all SLM tools including migrated admin tools.
 * Integrated as per Issue #729.
 */

import { computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getUserAppScreenUrl, type UserAppScreen } from '@/config/ssot-config'

const route = useRoute()
const router = useRouter()

// Navigation tabs for all tools. #20644: Vision and Batch moved to the user app; their tabs open it
// in a new tab, and their old paths here show where they went (views/tools/MovedToUserApp.vue).
const tabs: Array<{ id: string; nameKey: string; path: string; icon: string; userAppScreen?: UserAppScreen }> = [
  { id: 'fleet', nameKey: 'tools.toolsLayout.tabs.fleet', path: '/tools/fleet', icon: 'M5 12h14M5 12a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v4a2 2 0 01-2 2M5 12a2 2 0 00-2 2v4a2 2 0 002 2h14a2 2 0 002-2v-4a2 2 0 00-2-2m-2-4h.01M17 16h.01' },
  { id: 'terminal', nameKey: 'tools.toolsLayout.tabs.terminal', path: '/tools/terminal', icon: 'M8 9l3 3-3 3m5 0h3M5 20h14a2 2 0 002-2V6a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z' },
  { id: 'files', nameKey: 'tools.toolsLayout.tabs.files', path: '/tools/files', icon: 'M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z' },
  { id: 'browser', nameKey: 'tools.toolsLayout.tabs.browser', path: '/tools/browser', icon: 'M21 12a9 9 0 01-9 9m9-9a9 9 0 00-9-9m9 9H3m9 9a9 9 0 01-9-9m9 9c1.657 0 3-4.03 3-9s-1.343-9-3-9m0 18c-1.657 0-3-4.03-3-9s1.343-9 3-9m-9 9a9 9 0 019-9' },
  { id: 'novnc', nameKey: 'tools.toolsLayout.tabs.novnc', path: '/tools/novnc', icon: 'M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z' },
  { id: 'advanced-control', nameKey: 'tools.toolsLayout.tabs.advancedControl', path: '/tools/advanced-control', icon: 'M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065zM15 12a3 3 0 11-6 0 3 3 0 016 0z' },
  { id: 'voice', nameKey: 'tools.toolsLayout.tabs.voice', path: '/tools/voice', icon: 'M19 11a7 7 0 01-7 7m0 0a7 7 0 01-7-7m7 7v4m0 0H8m4 0h4m-4-8a3 3 0 01-3-3V5a3 3 0 116 0v6a3 3 0 01-3 3z' },
  { id: 'mcp', nameKey: 'tools.toolsLayout.tabs.mcp', path: '/tools/mcp', icon: 'M17 14v6m-3-3h6M6 10h2a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v2a2 2 0 002 2zm10 0h2a2 2 0 002-2V6a2 2 0 00-2-2h-2a2 2 0 00-2 2v2a2 2 0 002 2zM6 20h2a2 2 0 002-2v-2a2 2 0 00-2-2H6a2 2 0 00-2 2v2a2 2 0 002 2z' },
  { id: 'agents', nameKey: 'tools.toolsLayout.tabs.agents', path: '/tools/agents', icon: 'M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z' },
  { id: 'vision', nameKey: 'tools.toolsLayout.tabs.vision', path: '/tools/vision', userAppScreen: 'vision', icon: 'M15 12a3 3 0 11-6 0 3 3 0 016 0z M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z' },
  { id: 'batch', nameKey: 'tools.toolsLayout.tabs.batch', path: '/tools/batch', userAppScreen: 'batch', icon: 'M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10' },
]

// Get active tab based on current route
const activeTab = computed(() => {
  const path = route.path
  const tab = tabs.find(t => path.startsWith(t.path))
  return tab?.id ?? 'fleet'
})

function navigateTo(tab: (typeof tabs)[number]) {
  if (tab.userAppScreen) {
    window.open(getUserAppScreenUrl(tab.userAppScreen), '_blank', 'noopener')
    return
  }
  router.push(tab.path)
}

onMounted(() => {
  // If we're at /tools exactly, redirect to /tools/fleet
  if (route.path === '/tools' || route.path === '/tools/') {
    router.replace('/tools/fleet')
  }
})
</script>

<template>
  <div class="h-full flex flex-col overflow-hidden bg-autobot-bg-secondary">
    <!-- Header -->
    <div class="bg-autobot-bg-secondary border-b border-autobot-border px-6 py-4">
      <div class="flex items-center justify-between">
        <div class="flex items-center gap-4">
          <div class="flex items-center gap-2">
            <div class="p-2 bg-autobot-primary-bg rounded-lg">
              <svg class="w-5 h-5 text-autobot-primary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
              </svg>
            </div>
            <div>
              <h1 class="text-2xl font-bold text-autobot-text-primary">{{ $t('tools.toolsLayout.tools') }}</h1>
              <p class="text-sm text-autobot-text-tertiary">{{ $t('tools.toolsLayout.infrastructureAndManagementTools') }}</p>
            </div>
          </div>
        </div>
      </div>

      <!-- Tab Navigation -->
      <div class="flex gap-1 mt-4 -mb-4 overflow-x-auto">
        <button
          v-for="tab in tabs"
          :key="tab.id"
          @click="navigateTo(tab)"
          :class="[
            'px-4 py-2.5 text-sm font-medium rounded-t-lg transition-colors flex items-center gap-2 whitespace-nowrap',
            activeTab === tab.id
              ? 'bg-autobot-bg-secondary text-autobot-primary border-t border-x border-autobot-border -mb-px'
              : 'text-autobot-text-secondary hover:text-autobot-text-primary hover:bg-autobot-bg-hover'
          ]"
        >
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="tab.icon" />
          </svg>
          {{ $t(tab.nameKey) }}
        </button>
      </div>
    </div>

    <!-- Content Area -->
    <div class="flex-1 overflow-auto">
      <router-view />
    </div>
  </div>
</template>
