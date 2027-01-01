<script setup lang="ts">
import { BaseAlert } from '@autobot/ui'
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * SettingsView - Layout wrapper for settings subsections
 *
 * Provides navigation tabs for settings sub-routes and displays
 * the active sub-view via router-view.
 *
 * Issue #754: Added ARIA tablist/tab roles, aria-selected,
 * aria-current, accessible error/success messages.
 */

import { computed, ref, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'

const route = useRoute()
const router = useRouter()
// Tab names are i18n keys, rendered with $t in the template.

const error = ref<string | null>(null)
const success = ref<string | null>(null)

// Navigation tabs for settings sub-routes (all SLM settings - Issue #729)
const tabs = [
  { id: 'general', name: 'settings.nav.general', path: '/settings/general', icon: 'M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z M15 12a3 3 0 11-6 0 3 3 0 016 0z' },
  // Issue #737: Nodes tab removed - consolidated to Fleet Overview
  // Issue #11368: Infrastructure tab removed - consolidated into canonical /roles view
  { id: 'monitoring', name: 'settings.nav.monitoring', path: '/settings/monitoring', icon: 'M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z' },
  { id: 'notifications', name: 'settings.nav.notifications', path: '/settings/notifications', icon: 'M15 17h5l-1.405-1.405A2.032 2.032 0 0118 14.158V11a6.002 6.002 0 00-4-5.659V5a2 2 0 10-4 0v.341C7.67 6.165 6 8.388 6 11v3.159c0 .538-.214 1.055-.595 1.436L4 17h5m6 0v1a3 3 0 11-6 0v-1m6 0H9' },
  { id: 'security', name: 'settings.nav.security', path: '/settings/security', icon: 'M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z' },
  { id: 'api', name: 'settings.nav.api', path: '/settings/api', icon: 'M10 20l4-16m4 4l4 4-4 4M6 16l-4-4 4-4' },
  { id: 'backend', name: 'settings.nav.backend', path: '/settings/backend', icon: 'M5 12h14M5 12a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v4a2 2 0 01-2 2M5 12a2 2 0 00-2 2v4a2 2 0 002 2h14a2 2 0 002-2v-4a2 2 0 00-2-2' },
  // Issue #11129 P2: Company OS project disposal policy operator panel
  { id: 'disposal-policy', name: 'settings.nav.disposalPolicy', path: '/settings/disposal-policy', icon: 'M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16' },
  // Issue #11271 P3: Company OS findings policy operator panel
  { id: 'findings-policy', name: 'settings.nav.findingsPolicy', path: '/settings/findings-policy', icon: 'M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-6 9l2 2 4-4' },
  // Migrated from main AutoBot frontend - Issue #729
  { id: 'users', name: 'settings.nav.users', path: '/settings/admin/users', icon: 'M12 4.354a4 4 0 110 5.292M15 21H3v-1a6 6 0 0112 0v1zm0 0h6v-1a6 6 0 00-9-5.197M13 7a4 4 0 11-8 0 4 4 0 018 0z' },
  { id: 'cache', name: 'settings.nav.cache', path: '/settings/admin/cache', icon: 'M4 7v10c0 2.21 3.582 4 8 4s8-1.79 8-4V7M4 7c0 2.21 3.582 4 8 4s8-1.79 8-4M4 7c0-2.21 3.582-4 8-4s8 1.79 8 4m0 5c0 2.21-3.582 4-8 4s-8-1.79-8-4' },
  { id: 'prompts', name: 'settings.nav.prompts', path: '/settings/admin/prompts', icon: 'M8 10h.01M12 10h.01M16 10h.01M9 16H5a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v8a2 2 0 01-2 2h-5l-5 5v-5z' },
  { id: 'personality', name: 'settings.nav.personality', path: '/settings/admin/personality', icon: 'M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z' },
  { id: 'secrets', name: 'settings.nav.secrets', path: '/settings/admin/secrets', icon: 'M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z' },
  { id: 'log-forwarding', name: 'settings.nav.logForwarding', path: '/settings/admin/log-forwarding', icon: 'M12 19l9 2-9-18-9 18 9-2zm0 0v-8' },
  // #19217: the one web research editor; the main app shows a read-only status that links here
  { id: 'web-research', name: 'settings.nav.webResearch', path: '/settings/admin/web-research', icon: 'M21 12a9 9 0 11-18 0 9 9 0 0118 0zM3.6 9h16.8M3.6 15h16.8M12 3a15 15 0 010 18M12 3a15 15 0 000 18' },
  // #20605: theme packages on the main backend, moved from the main app's /slm/themes
  { id: 'themes', name: 'settings.nav.themes', path: '/settings/admin/themes', icon: 'M4 5a1 1 0 011-1h4a1 1 0 011 1v12a4 4 0 01-8 0V5zm0 0h0m6 3.5l2.5-2.5a1 1 0 011.414 0l2.829 2.829a1 1 0 010 1.414L11 18.5m-3 2.5h9a1 1 0 001-1v-4a1 1 0 00-1-1h-4' },
  // Issue #2371: LLM config moved from main frontend to SLM admin
  { id: 'llm', name: 'settings.nav.llm', path: '/settings/admin/llm', icon: 'M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z' },
  // #23316: TTS worker settings (the audio watermark switch)
  { id: 'tts-worker', name: 'settings.nav.ttsWorker', path: '/settings/admin/tts-worker', icon: 'M19 11a7 7 0 01-7 7m0 0a7 7 0 01-7-7m7 7v4m0 0H8m4 0h4m-4-8a3 3 0 01-3-3V5a3 3 0 116 0v6a3 3 0 01-3 3z' },
  // GH#8998 / #10488: LLM fallback monitoring moved from user frontend to SLM admin
  { id: 'llm-fallbacks', name: 'settings.nav.llmFallbacks', path: '/settings/admin/llm-fallbacks', icon: 'M13 10V3L4 14h7v7l9-11h-7z' },
  // #10488 Workstream A: read-only budget policy audit
  { id: 'budget-audit', name: 'settings.nav.budgetAudit', path: '/settings/admin/budget-audit', icon: 'M9 7h6m0 10v-3m-3 3h.01M9 17h.01M9 14h.01M12 14h.01M15 11h.01M12 11h.01M9 11h.01M7 21h10a2 2 0 002-2V5a2 2 0 00-2-2H7a2 2 0 00-2 2v14a2 2 0 002 2z' },
  // MVA-1735: SSO/OIDC provider configuration
  { id: 'sso', name: 'settings.nav.sso', path: '/settings/admin/sso', icon: 'M15 7a2 2 0 012 2m4 0a6 6 0 01-7.743 5.743L11 17H9v2H7v2H4a1 1 0 01-1-1v-2.586a1 1 0 01.293-.707l5.964-5.964A6 6 0 1121 9z' },
  // Issue #17040: orphan-storage preview (proposes via approval-gates only),
  // orphan-resource repair, and audit -- reachable through this same tab bar
  // so the router's existing admin-route guard covers it automatically.
  { id: 'data-hygiene', name: 'dataHygiene.tabName', path: '/settings/admin/data-hygiene', icon: 'M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16' },
  // #20465: chat approval settings (admin route guard applies via the router meta)
  { id: 'chat-approval', name: 'settings.nav.chatApproval', path: '/settings/admin/chat-approval', icon: 'M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z' },
  // #19802: the AutoBot config blob
  { id: 'autobot-config', name: 'autobotConfigSettings.tabName', path: '/settings/admin/autobot-config', icon: 'M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z' },
  // #17814: external MCP servers; the built-in bridges are Tools > MCP Registry
  { id: 'mcp-servers', name: 'settings.nav.mcpServers', path: '/settings/admin/mcp-servers', icon: 'M21.75 17.25v-.228a4.5 4.5 0 00-.12-1.03l-2.268-9.64a3.375 3.375 0 00-3.285-2.602H7.923a3.375 3.375 0 00-3.285 2.602l-2.268 9.64a4.5 4.5 0 00-.12 1.03v.228m19.5 0a3 3 0 01-3 3H5.25a3 3 0 01-3-3m19.5 0a3 3 0 00-3-3H5.25a3 3 0 00-3 3' },
  // #17815: model pricing and the sandbox inspector, moved from the main app
  { id: 'pricing', name: 'settings.nav.pricing', path: '/settings/admin/pricing', icon: 'M12 6v12m-3-2.818l.879.659c1.171.879 3.07.879 4.242 0 1.172-.879 1.172-2.303 0-3.182C13.536 12.219 12.768 12 12 12c-.725 0-1.45-.22-2.003-.659-1.106-.879-1.106-2.303 0-3.182s2.9-.879 4.006 0l.415.33M21 12a9 9 0 11-18 0 9 9 0 0118 0z' },
  { id: 'sandbox', name: 'settings.nav.sandbox', path: '/settings/admin/sandbox', icon: 'M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z' },
  // #17813: installation-wide switches, moved from the main app's preferences
  { id: 'feature-flags', name: 'settings.nav.featureFlags', path: '/settings/admin/feature-flags', icon: 'M3 3v1.5M3 21v-6m0 0l2.77-.693a9 9 0 016.208.682l.108.054a9 9 0 006.086.71l3.114-.732a48.524 48.524 0 01-.005-10.499l-3.11.732a9 9 0 01-6.085-.711l-.108-.054a9 9 0 00-6.208-.682L3 4.5M3 15V4.5' },
  { id: 'schedulers', name: 'settings.nav.schedulers', path: '/settings/admin/schedulers', icon: 'M12 6v6h4.5m4.5 0a9 9 0 11-18 0 9 9 0 0118 0z' },
  { id: 'telegram', name: 'settings.nav.telegram', path: '/settings/admin/telegram', icon: 'M6 12L3.269 3.126A59.768 59.768 0 0121.485 12 59.77 59.77 0 013.27 20.876L5.999 12zm0 0h7.5' },
  { id: 'desktop-connection', name: 'settings.nav.desktopConnection', path: '/settings/admin/desktop-connection', icon: 'M9 17.25v1.007a3 3 0 01-.879 2.122L7.5 21h9l-.621-.621A3 3 0 0115 18.257V17.25m6-12V15a2.25 2.25 0 01-2.25 2.25H5.25A2.25 2.25 0 013 15V5.25A2.25 2.25 0 015.25 3h13.5A2.25 2.25 0 0121 5.25z' },
  { id: 'provider-keys', name: 'settings.nav.providerKeys', path: '/settings/admin/provider-keys', icon: 'M15.75 5.25a3 3 0 013 3m3 0a6 6 0 01-7.029 5.912c-.563-.097-1.159.026-1.563.43L10.5 17.25H8.25v2.25H6v2.25H2.25v-2.818c0-.597.237-1.17.659-1.591l6.499-6.499c.404-.404.527-1 .43-1.563A6 6 0 1121.75 8.25z' },
  // Issue: NPU Workers consolidated to Fleet Overview /fleet/npu (Worker Registry sub-tab)
]

// Get active tab based on current route. Match the most-specific (longest) path
// prefix so nested paths like /settings/admin/llm-fallbacks do not resolve to the
// shorter /settings/admin/llm tab (GH#8998 / #10488).
const activeTab = computed(() => {
  const path = route.path
  const tab = tabs
    .filter(t => path.startsWith(t.path))
    .sort((a, b) => b.path.length - a.path.length)[0]
  return tab?.id ?? 'general'
})

function navigateTo(path: string) {
  router.push(path)
}


onMounted(() => {
  // If we're at /settings exactly, redirect to /settings/general
  if (route.path === '/settings' || route.path === '/settings/') {
    router.replace('/settings/general')
  }
})
</script>

<template>
  <div class="h-full flex flex-col overflow-hidden bg-autobot-bg-secondary">
    <!-- Header -->
    <div class="bg-autobot-bg-secondary border-b border-autobot-border px-6 py-4">
      <div class="flex items-center justify-between">
        <div class="flex items-center gap-4">
          <h1 class="text-2xl font-bold text-autobot-text-primary">{{ $t('settingsView.settings') }}</h1>
          <p class="text-sm text-autobot-text-tertiary">{{ $t('settingsView.configureSystemSettingsAnd') }}</p>
        </div>
      </div>

      <!-- Tab Navigation -->
      <div
        class="flex gap-1 mt-4 -mb-4 overflow-x-auto"
        role="tablist"
        :aria-label="$t('settingsView.settingsSections')"
      >
        <button
          v-for="tab in tabs"
          :key="tab.id"
          @click="navigateTo(tab.path)"
          role="tab"
          :aria-selected="activeTab === tab.id"
          :aria-current="activeTab === tab.id ? 'page' : undefined"
          :class="[
            'px-4 py-2.5 text-sm font-medium rounded-t-lg transition-colors flex items-center gap-2 whitespace-nowrap',
            activeTab === tab.id
              ? 'bg-autobot-bg-secondary text-autobot-primary border-t border-x border-autobot-border -mb-px'
              : 'text-autobot-text-secondary hover:text-autobot-text-primary hover:bg-autobot-bg-hover'
          ]"
        >
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="tab.icon" />
          </svg>
          {{ $t(tab.name) }}
        </button>
      </div>
    </div>

    <!-- Messages -->
    <BaseAlert v-if="error" variant="error" class="mx-6 mt-4" :message="error" />
    <BaseAlert v-if="success" variant="success" class="mx-6 mt-4" :message="success" />

    <!-- Content Area -->
    <div class="flex-1 overflow-auto">
      <router-view />
    </div>
  </div>
</template>
