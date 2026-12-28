<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  RealtimePriceNotice -- what to do when a realtime call was refused for an unknown model price (#16326):
  an administrator gets the link to the pricing page, anyone else is told to ask one.
-->
<template>
  <p class="m-0 text-sm" data-testid="voice-price-notice">
    <RouterLink v-if="userStore.isAdmin" class="underline" to="/admin/pricing" @click="$emit('follow')">
      {{ $t('chat.voice.realtimePriceSet') }}
    </RouterLink>
    <span v-else>{{ $t('chat.voice.realtimePriceAsk') }}</span>
  </p>
</template>

<script setup lang="ts">
import { useUserStore } from '@/stores/useUserStore'

defineEmits<{ (e: 'follow'): void }>()
const userStore = useUserStore()
</script>
