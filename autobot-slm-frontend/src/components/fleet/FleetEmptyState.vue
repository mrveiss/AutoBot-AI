<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss
-->
<script setup lang="ts">
/**
 * What the fleet page shows in place of a node grid. A read that failed outright says so; only a
 * read that succeeded and found nothing says "no nodes registered" (#21735 review).
 */
import { EmptyState, Icon } from '@autobot/ui'
import { useFleetStore } from '@/stores/fleet'

const emit = defineEmits<{ add: [] }>()
const fleetStore = useFleetStore()
</script>

<template>
  <div v-if="fleetStore.nodesError" class="card p-12 text-center text-autobot-error" role="alert" data-testid="fleet-load-error">
    {{ $t('fleetOverview.loadFailed', { message: fleetStore.nodesError }) }}
  </div>
  <div v-else class="card p-12">
    <EmptyState :heading-level="3">
      <template #icon><Icon name="server" size="3xl" /></template>
      <template #title>{{ $t('fleetOverview.noNodesRegistered') }}</template>
      <template #description>{{ $t('fleetOverview.addANodeTo') }}</template>
      <template #actions>
        <button @click="emit('add')" class="btn btn-primary">{{ $t('fleetOverview.addFirstNode') }}</button>
      </template>
    </EmptyState>
  </div>
</template>
