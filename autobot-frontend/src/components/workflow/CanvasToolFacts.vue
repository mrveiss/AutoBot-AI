<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  #14852: the catalogue's facts on a tool node. The address is text, not a link: a link inside a node
  that is itself a button would add a second tab stop, and the tool's own view carries the link.
-->
<script setup lang="ts">
import { computed } from 'vue'
import { ownOriginImage } from '@/composables/llc/toolText'

const props = defineProps<{ data: unknown }>()
const facts = computed(() => (props.data ?? {}) as { url?: string | null; logo_url?: string | null; tags?: string[] })
const logo = computed(() => ownOriginImage(facts.value.logo_url))
const line = computed(() => [facts.value.url, ...(facts.value.tags ?? [])].filter(Boolean).join(' · '))
</script>

<template>
  <div v-if="logo || line" class="flex min-w-0 items-center gap-1 text-xs text-autobot-text-muted"
    data-testid="tool-node-facts">
    <img v-if="logo" :src="logo" alt="" class="h-4 w-4 object-contain" />
    <span class="min-w-0 truncate" :title="line" :aria-label="line">{{ line }}</span>
  </div>
</template>
