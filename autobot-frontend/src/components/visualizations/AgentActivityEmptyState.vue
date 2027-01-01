<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  What the Agent Activity Monitor shows without agents: that there are none, or why they could not be read (#21941).
-->
<template>
  <EmptyState :description="$t(messageKey)" compact>
    <template #icon><Icon :name="failure ? 'exclamation-triangle' : 'pause-circle'" size="xl" /></template>
    <template v-if="failure === 'session'" #actions>
      <RouterLink v-slot="{ href, navigate }" :to="here" custom>
        <a :href="href" class="text-sm font-medium underline" @click="signIn(navigate, $event)">
          {{ $t('visualizations.agentActivity.signIn') }}
        </a>
      </RouterLink>
    </template>
  </EmptyState>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { EmptyState } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { loginRoute } from '@/router/redirectTarget'
import { useUserStore } from '@/stores/useUserStore'
import type { AgentLoadFailure } from '@/composables/visualizations/useAgentActivityData'

const props = defineProps<{ failure: AgentLoadFailure | null }>()

const MESSAGE_KEYS: Record<AgentLoadFailure, string> = {
  session: 'visualizations.agentActivity.sessionExpired',
  server: 'visualizations.agentActivity.serviceUnavailable',
  network: 'visualizations.agentActivity.offline',
  other: 'visualizations.agentActivity.loadError',
}
const route = useRoute()
// The page being looked at, however it was reached: a visit that `/` led here comes back here too.
const here = computed(() => loginRoute({ fullPath: route.fullPath, redirectedFrom: undefined }))
const messageKey = computed(() => (props.failure ? MESSAGE_KEYS[props.failure] : 'visualizations.agentActivity.noAgents'))

/** The router sends a person who counts as signed in from the login page to the home page, so the session ends first. */
function signIn(navigate: (e?: MouseEvent) => unknown, event: MouseEvent): void {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return // the browser opens it beside this page
  useUserStore().logout()
  void navigate(event)
}
</script>
