<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * Sidebar Navigation Component
 *
 * Main navigation sidebar for SLM Admin.
 * Includes fleet health summary, navigation items, and user controls.
 * Issue #741: Added Code Sync navigation with update badge.
 * Issue #754: Added ARIA attributes, keyboard navigation, high contrast toggle.
 */

import { BaseTooltip, BrandMark, usePollingJob } from '@autobot/ui'
import { computed, onMounted, ref, watch } from 'vue'
import LanguageSwitcher from '@/components/common/LanguageSwitcher.vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useFleetStore } from '@/stores/fleet'
import { useAuthStore } from '@/stores/auth'
import { useCodeSync } from '@/composables/useCodeSync'
import { useSystemUpdates } from '@/composables/useSystemUpdates'
import { useSlmTheme } from '@/composables/useSlmTheme'
import { useKeyboardNav } from '@/composables/useAccessibility'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const fleetStore = useFleetStore()
const authStore = useAuthStore()
const codeSync = useCodeSync()
const systemUpdates = useSystemUpdates()
const theme = useSlmTheme()

// Polling interval for code sync + system updates status (1 minute)
const STATUS_POLL_INTERVAL = 60000

// Combined badge count for sidebar
const combinedUpdateCount = computed(() =>
  (systemUpdates.updateCount.value || 0) +
  (codeSync.outdatedCount.value || 0),
)

const hasCombinedUpdates = computed(() => combinedUpdateCount.value > 0)

// Badge fill and its paired ink: the bar accent with its dark badge ink when system
// updates are present, warning with its dark ink when only code sync is pending
const badgeStyle = computed(() =>
  systemUpdates.updateCount.value > 0
    ? { background: 'var(--slm-bar-on)', color: 'var(--slm-badge-fg)' }
    : { background: 'var(--color-warning)', color: 'var(--text-on-warning)' },
)

interface NavItem {
  name: string
  path: string
  icon: string
  showBadge?: boolean
  adminOnly?: boolean
}

const navItems: NavItem[] = [
  { name: t('common.sidebar.fleetOverview'), path: '/fleet', icon: 'grid' },
  // Issue #850: Consolidated Services and Roles into Orchestration
  // Issue #15224: /services retired — per-node service control lives in the
  // Orchestration per-node tab, so the standalone nav entry is removed too.
  { name: t('common.sidebar.orchestration'), path: '/orchestration', icon: 'orchestration' },
  // Issue #4706: Wire RolesView into router
  { name: t('common.sidebar.roles'), path: '/roles', icon: 'roles' },
  { name: t('common.sidebar.deployments'), path: '/deployments', icon: 'rocket' },
  { name: t('common.sidebar.backups'), path: '/backups', icon: 'database' },
  // Issue #15225: points directly at the consolidated Orchestration tab
  // rather than the /replications compat redirect.
  { name: t('common.sidebar.replication'), path: '/orchestration/replication', icon: 'replicate' },
  // Issue #760: Agents — local + external (merged)
  { name: t('common.sidebar.agents'), path: '/agents', icon: 'agents' },
  // Issue #731: Skills system management
  { name: t('common.sidebar.skills'), path: '/skills', icon: 'skills' },
  // Issue #840: Updates moved into Maintenance tab
  { name: t('common.sidebar.maintenance'), path: '/maintenance', icon: 'wrench', showBadge: true },
  { name: t('common.sidebar.settings'), path: '/settings', icon: 'cog' },
  // Issue #752: Performance moved into Monitoring tab
  { name: t('common.sidebar.monitoring'), path: '/monitoring', icon: 'chart' },
  { name: t('common.sidebar.security'), path: '/security', icon: 'shield' },
  { name: t('common.sidebar.tools'), path: '/tools', icon: 'tools' },
  // GH#8996 / #10488: Shared chat links — admin-only operator view
  { name: t('common.sidebar.sharedLinks'), path: '/shared-links', icon: 'link', adminOnly: true },
]

const currentPath = computed(() => route.path)

// Admin-only nav items (e.g. Shared Links) are hidden from non-admins;
// the router guard also redirects them away from admin routes.
const visibleNavItems = computed(() =>
  navItems.filter((item) => !item.adminOnly || authStore.isAdmin),
)

/**
 * Check if a nav item is active, supporting :tab? subroutes.
 */
function isItemActive(itemPath: string): boolean {
  const cp = currentPath.value
  return cp === itemPath || cp.startsWith(itemPath + '/')
}

const healthClass = computed(() => {
  switch (fleetStore.overallHealth) {
    case 'healthy': return 'bg-autobot-success'
    case 'degraded': return 'bg-autobot-warning'
    case 'unhealthy': return 'bg-autobot-error'
    default: return 'bg-autobot-dot-idle'
  }
})

const healthLabel = computed(() => {
  return t('common.sidebar.fleetHealthStatus', { status: fleetStore.overallHealth || t('common.sidebar.unknown') })
})

/**
 * Navigate to a path.
 */
function navigate(path: string): void {
  router.push(path)
}

const navButtons = ref<HTMLElement[]>([])

function setNavButton(el: unknown, index: number): void {
  if (el instanceof HTMLElement) navButtons.value[index] = el
}

// Keep one slot per visible item: a removed tail item (admin-only entry after a role change)
// must not leave a hole that End / wrap-around would target. Post-flush, after the refs settle.
watch(() => visibleNavItems.value.length, (count) => { navButtons.value.length = count }, { flush: 'post' })

// Arrow / Home / End navigation of the menu comes from the shared a11y composable (#754).
const navKeys = useKeyboardNav(navButtons, { orientation: 'vertical', wrap: true })

/**
 * Handle user logout.
 */
function handleLogout(): void {
  authStore.logout()
}

/**
 * Refresh code sync status from backend.
 */
async function refreshCodeSyncStatus(): Promise<void> {
  await codeSync.fetchStatus()
}

async function refreshStatusPolling(): Promise<void> {
  await Promise.all([
    refreshCodeSyncStatus(),
    systemUpdates.fetchSummary(),
  ])
}

// #19482: usePollingJob for scope disposal. No consecutiveErrorLimit and no paused
// alert: this is a 60s status poll in the app chrome, where a banner would be the
// wrong surface, so it keeps polling through failures as before.
const statusPoller = usePollingJob(refreshStatusPolling, { intervalMs: STATUS_POLL_INTERVAL, maxAttempts: Infinity })

onMounted(() => {
  if (!authStore.isAuthenticated) return
  // The first tick fetches code sync and system updates now; then every minute.
  statusPoller.start('')
})
</script>

<template>
  <aside
    class="w-64 bg-(--slm-bar) text-(--slm-bar-fg) flex flex-col"
    :aria-label="$t('common.sidebar.sidebarNavigationAria')"
  >
    <!-- Logo & Title -->
    <div class="p-4 border-b border-(--slm-bar-line)">
      <!-- #24116: the link is what the keyboard reaches, so it carries the badge's explanation. The
           explanation is narrower than the sidebar, so that a narrow window does not cut it off. -->
      <BaseTooltip placement="bottom">
        <template #content>
          <span class="block w-48">{{ $t('common.sidebar.slmBadgeExplained') }}</span>
        </template>
        <template #default="{ describedby }">
          <RouterLink
            to="/fleet"
            :aria-label="$t('common.sidebar.homeAria')"
            :aria-describedby="describedby"
            class="flex items-center gap-3 rounded-md hover:bg-(--slm-bar-hover)"
          >
            <BrandMark :size="40" />
            <div>
              <div class="flex items-center gap-2">
                <h1 class="font-bold text-lg">{{ $t('common.sidebar.sLMAdmin') }}</h1>
                <span
                  data-testid="slm-badge"
                  class="px-2 py-1 rounded-sm text-xs font-bold tracking-wider bg-(--slm-badge-bg) text-(--slm-badge-fg)"
                >{{ $t('common.sidebar.slmBadge') }}</span>
              </div>
              <p class="text-xs text-(--slm-bar-muted)">{{ $t('common.sidebar.serviceLifecycleManager') }}</p>
            </div>
          </RouterLink>
        </template>
      </BaseTooltip>
    </div>

    <!-- Fleet Health Summary -->
    <div class="p-4 border-b border-(--slm-bar-line)" role="status" :aria-label="healthLabel">
      <div class="flex items-center gap-2 mb-2">
        <div
          :class="['w-3 h-3 rounded-full', healthClass]"
          role="img"
          :aria-label="healthLabel"
        ></div>
        <span class="text-sm font-medium">{{ $t('common.sidebar.fleetHealth') }}</span>
      </div>
      <div class="grid grid-cols-2 gap-2 text-xs">
        <div class="flex justify-between">
          <span class="text-(--slm-bar-muted)">{{ $t('common.sidebar.total') }}</span>
          <span>{{ fleetStore.fleetSummary.total_nodes }}</span>
        </div>
        <div class="flex justify-between">
          <span class="text-(--slm-bar-ok)">{{ $t('common.sidebar.healthy') }}</span>
          <span>{{ fleetStore.fleetSummary.healthy_nodes }}</span>
        </div>
        <div class="flex justify-between">
          <span class="text-(--slm-bar-warn)">{{ $t('common.sidebar.degraded') }}</span>
          <span>{{ fleetStore.fleetSummary.degraded_nodes }}</span>
        </div>
        <div class="flex justify-between">
          <span class="text-(--slm-bar-alert)">{{ $t('common.sidebar.unhealthy') }}</span>
          <span>{{ fleetStore.fleetSummary.unhealthy_nodes }}</span>
        </div>
      </div>
    </div>

    <!-- Navigation -->
    <nav class="flex-1 p-4" :aria-label="$t('common.sidebar.mainNavigationAria')">
      <ul class="space-y-1" role="menubar" aria-orientation="vertical">
        <li v-for="(item, index) in visibleNavItems" :key="item.path" role="none">
          <button
            @click="navigate(item.path)"
            :ref="(el) => setNavButton(el, index)"
            @keydown="navKeys.handleKeyDown"
            @focus="navKeys.activeIndex.value = index"
            :aria-current="isItemActive(item.path) ? 'page' : undefined"
            role="menuitem"
            :tabindex="isItemActive(item.path) ? 0 : -1"
            :class="[
              'w-full flex items-center gap-3 px-3 py-2 rounded-lg border-l-(length:--nav-on-bw) transition-colors',
              isItemActive(item.path)
                ? 'bg-autobot-primary text-autobot-text-on-primary border-(--slm-bar-on)'
                : 'text-(--slm-bar-fg) border-transparent hover:bg-(--slm-bar-hover)'
            ]"
          >
            <span class="w-5 h-5 flex items-center justify-center" aria-hidden="true">
              <!-- Icons -->
              <svg v-if="item.icon === 'grid'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2V6zM14 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2V6zM4 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2v-2zM14 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2v-2z" />
              </svg>
              <svg v-else-if="item.icon === 'server'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 12h14M5 12a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v4a2 2 0 01-2 2M5 12a2 2 0 00-2 2v4a2 2 0 002 2h14a2 2 0 002-2v-4a2 2 0 00-2-2m-2-4h.01M17 16h.01" />
              </svg>
              <svg v-else-if="item.icon === 'rocket'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z" />
              </svg>
              <svg v-else-if="item.icon === 'database'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 7v10c0 2.21 3.582 4 8 4s8-1.79 8-4V7M4 7c0 2.21 3.582 4 8 4s8-1.79 8-4M4 7c0-2.21 3.582-4 8-4s8 1.79 8 4m0 5c0 2.21-3.582 4-8 4s-8-1.79-8-4" />
              </svg>
              <svg v-else-if="item.icon === 'switch'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4" />
              </svg>
              <svg v-else-if="item.icon === 'replicate'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z" />
              </svg>
              <!-- Issue #741: Download icon for Code Sync -->
              <svg v-else-if="item.icon === 'download'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
              </svg>
              <!-- Issue #760: Agents icon for Agent Configuration -->
              <svg v-else-if="item.icon === 'agents'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z" />
              </svg>
              <!-- Issue #786: Infrastructure setup wizard icon -->
              <svg v-else-if="item.icon === 'infra'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z" />
              </svg>
              <!-- Issue #838: Orchestration icon (play/network) -->
              <svg v-else-if="item.icon === 'orchestration'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M14.752 11.168l-3.197-2.132A1 1 0 0010 9.87v4.263a1 1 0 001.555.832l3.197-2.132a1 1 0 000-1.664z" />
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
              <!-- Issue #840: Updates icon (arrow-up-circle) -->
              <svg v-else-if="item.icon === 'updates'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 11l3-3m0 0l3 3m-3-3v8m0-13a9 9 0 110 18 9 9 0 010-18z" />
              </svg>
              <!-- Issue #841: Roles icon (identification/tag) -->
              <svg v-else-if="item.icon === 'roles'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M7 7h.01M7 3h5c.512 0 1.024.195 1.414.586l7 7a2 2 0 010 2.828l-7 7a2 2 0 01-2.828 0l-7-7A1.994 1.994 0 013 12V7a4 4 0 014-4z" />
              </svg>
              <!-- Issue #15224: 'services' icon retired along with the
                   standalone /services nav item it illustrated. -->
              <svg v-else-if="item.icon === 'wrench'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
              </svg>
              <svg v-else-if="item.icon === 'cog'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
              </svg>
              <!-- Issue #752: Performance/speedometer icon -->
              <svg v-else-if="item.icon === 'performance'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z" />
              </svg>
              <svg v-else-if="item.icon === 'chart'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z" />
              </svg>
              <svg v-else-if="item.icon === 'shield'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z" />
              </svg>
              <svg v-else-if="item.icon === 'tools'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M11.42 15.17 17.25 21A2.652 2.652 0 0 0 21 17.25l-5.877-5.877M11.42 15.17l2.496-3.03c.317-.384.74-.626 1.208-.766M11.42 15.17l-4.655 5.653a2.548 2.548 0 1 1-3.586-3.586l6.837-5.63m5.108-.233c.55-.164 1.163-.188 1.743-.14a4.5 4.5 0 0 0 4.486-6.336l-3.276 3.277a3.004 3.004 0 0 1-2.25-2.25l3.276-3.276a4.5 4.5 0 0 0-6.336 4.486c.091 1.076-.071 2.264-.904 2.95l-.102.085m-1.745 1.437L5.909 7.5H4.5L2.25 3.75l1.5-1.5L7.5 4.5v1.409l4.26 4.26m-1.745 1.437 1.745-1.437m6.615 8.206L15.75 15.75M4.867 19.125h.008v.008h-.008v-.008Z" />
              </svg>
              <!-- GH#8996: Shared Links icon (link/chain) -->
              <svg v-else-if="item.icon === 'link'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13.828 10.172a4 4 0 010 5.656l-3 3a4 4 0 01-5.656-5.656l1.5-1.5m6.328-1.328a4 4 0 010-5.656l3-3a4 4 0 015.656 5.656l-1.5 1.5" />
              </svg>
              <!-- Issue #731: Skills icon (lightning bolt / sparkle) -->
              <svg v-else-if="item.icon === 'skills'" class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z" />
              </svg>
            </span>
            <span class="flex-1 text-left">{{ item.name }}</span>
            <!-- Combined badge: system updates + code sync -->
            <span
              v-if="item.showBadge && hasCombinedUpdates"
              class="nav-badge"
              :style="badgeStyle"
              :aria-label="$t('common.sidebar.updatesAvailableAria', { count: combinedUpdateCount })"
              role="status"
            >
              {{ combinedUpdateCount }}
            </span>
          </button>
        </li>
      </ul>
    </nav>

    <!-- User & Logout -->
    <div class="p-4 border-t border-(--slm-bar-line)">
      <!-- #14781: the console carries 11 locales; this is how a user reaches them -->
      <LanguageSwitcher />

      <!-- Issue #754: High contrast toggle -->
      <button
        @click="theme.toggleContrast()"
        class="w-full flex items-center gap-2 px-3 py-2 mb-2 text-sm text-(--slm-bar-fg) hover:bg-(--slm-bar-hover) rounded-lg transition-colors"
        :aria-pressed="theme.isContrast.value"
        :aria-label="$t('common.sidebar.toggleHighContrastAria')"
      >
        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 3v1m0 16v1m9-9h-1M4 12H3m15.364 6.364l-.707-.707M6.343 6.343l-.707-.707m12.728 0l-.707.707M6.343 17.657l-.707.707M16 12a4 4 0 11-8 0 4 4 0 018 0z" />
        </svg>
        <span>{{ theme.isContrast.value ? $t('common.sidebar.standardMode') : $t('common.sidebar.highContrast') }}</span>
      </button>

      <div class="flex items-center justify-between mb-2">
        <div class="flex items-center gap-2">
          <div
            class="w-8 h-8 bg-autobot-primary text-autobot-text-on-primary rounded-full flex items-center justify-center text-sm font-medium"
            aria-hidden="true"
          >
            {{ authStore.user?.username?.charAt(0).toUpperCase() || $t('common.sidebar.user').charAt(0) }}
          </div>
          <div>
            <p class="text-sm font-medium">{{ authStore.user?.username || $t('common.sidebar.user') }}</p>
            <p class="text-xs text-(--slm-bar-muted)">{{ authStore.isAdmin ? $t('common.sidebar.admin') : $t('common.sidebar.user') }}</p>
          </div>
        </div>
        <button
          @click="handleLogout"
          class="p-2 text-(--slm-bar-muted) hover:text-(--slm-bar-fg) hover:bg-(--slm-bar-hover) rounded-lg transition-colors"
          :aria-label="$t('common.sidebar.logOutAria')"
        >
          <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
          </svg>
        </button>
      </div>
      <p class="text-xs text-(--slm-bar-muted)">{{ $t('common.sidebar.sLMAdminV10') }}</p>
    </div>
  </aside>
</template>

<style scoped>
/* Combined navigation badge for Updates (system + code sync) */
.nav-badge {
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 9px;
  font-size: 11px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
  line-height: 1;
}
</style>
