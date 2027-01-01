<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * Main App Component
 *
 * Issue #741: Added UpdateNotification for code sync alerts.
 * Issue #754: Added SkipLink, ARIA landmarks, high contrast init.
 */

import { onMounted, watch, computed } from 'vue'
import { RouterView, useRoute } from 'vue-router'
import Sidebar from '@/components/common/Sidebar.vue'
import { SkipLink, ToastContainer, provideToast } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import UpdateNotification from '@/components/UpdateNotification.vue'
import { useFleetStore } from '@/stores/fleet'
import { useAuthStore } from '@/stores/auth'
import { useProvisionStore } from '@/stores/provision'
import { useSlmWebSocket } from '@/composables/useSlmWebSocket'
import { useSlmDensity } from '@/composables/useSlmDensity'
import { useSlmTheme } from '@/composables/useSlmTheme'
import { lastSyncActions } from '@/composables/syncActions'
import { ensureTimezone } from '@/composables/useTimezone'
import FleetIncompleteNotice from '@/components/FleetIncompleteNotice.vue'
import OptionalStepWarnings from '@/components/OptionalStepWarnings.vue'

provideToast()

const { t } = useI18n()
const route = useRoute()
const fleetStore = useFleetStore()
const authStore = useAuthStore()
const provisionStore = useProvisionStore()
const ws = useSlmWebSocket()
const theme = useSlmTheme()
const density = useSlmDensity()

const isLoginPage = computed(() => route.name === 'login')

// Watch for authentication changes
watch(
  () => authStore.isAuthenticated,
  async (isAuthenticated) => {
    if (isAuthenticated) {
      await initializeApp()
    } else {
      ws.disconnect()
      lastSyncActions.value = [] // they name nodes: nothing of them outlives the session
      // #21849: nor do the provisioning run (its socket, log and poller) and the fleet list.
      provisionStore.reset()
      fleetStore.$reset()
    }
  }
)

async function initializeApp(): Promise<void> {
  // Load configured timezone for date formatting across all views
  ensureTimezone()

  // Load initial fleet data
  await fleetStore.fetchNodes().catch(() => {}) // the shell tells it; the live updates start anyway
  if (!authStore.isAuthenticated) return // signed out while it was read

  // Connect WebSocket for real-time updates
  ws.connect()
  ws.subscribeAll()

  // Handle real-time health updates
  ws.onHealthUpdate((nodeId, health) => {
    fleetStore.updateNodeHealth(nodeId, health)
  })

  ws.onNodeStatus((nodeId, status) => {
    fleetStore.updateNodeStatus(nodeId, status)
  })
}

onMounted(async () => {
  // #18239: restore the saved theme (light / dark / contrast / mono) from localStorage
  theme.init()
  // #22008: and the saved layout density
  density.init()

  if (authStore.isAuthenticated) {
    await initializeApp()
  }
})
</script>

<template>
  <!-- Issue #754: Skip link for keyboard navigation -->
  <SkipLink :label="t('common.skipLink.mainContent')" />
  <FleetIncompleteNotice />
  <!-- Canonical toast notification container (GH#7449) -->
  <ToastContainer
    :label="$t('common.toastContainer.notifications')"
    :dismiss-label="$t('common.toastContainer.dismissNotification')"
  />

  <!-- Login page - no sidebar -->
  <template v-if="isLoginPage">
    <RouterView />
  </template>

  <!-- Authenticated pages - with sidebar -->
  <template v-else>
    <div class="flex flex-col min-h-screen bg-autobot-bg-tertiary">
      <!-- #24116: the stripe that sets the SLM apart from the main app at first sight -->
      <div class="h-1 shrink-0 bg-(--slm-stripe)" aria-hidden="true"></div>
      <div class="flex flex-1">
        <Sidebar />
        <div class="flex-1 flex flex-col overflow-hidden">
          <!-- Issue #741: Top-bar notification for code updates -->
          <UpdateNotification />
          <OptionalStepWarnings />
          <main
            id="main-content"
            class="flex-1 overflow-auto"
            :aria-label="$t('common.app.mainContentAria')"
          >
            <RouterView />
          </main>
        </div>
      </div>
    </div>
  </template>
</template>
