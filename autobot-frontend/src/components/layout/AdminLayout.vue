<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  AdminLayout (#19833): the shell of the main app's permission-gated /admin
  section. It owns the section header and renders the active admin page
  through a nested <router-view>; access is decided by the router guard, never here.
-->
<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { PageHeader } from '@autobot/ui'

const { t } = useI18n()

// This section is the scroll container and stays mounted across admin pages, so it would open the next page
// where the last one was left (#20407). Only a new path does: a query change keeps the reader's place.
const route = useRoute()
const scroller = ref<HTMLElement | null>(null)
watch(
  () => route.path,
  () => {
    if (scroller.value) scroller.value.scrollTop = 0
  },
)
</script>

<template>
  <section ref="scroller" class="admin-layout h-full overflow-auto" :aria-label="t('admin.layout.ariaLabel')">
    <PageHeader
      class="admin-layout__header"
      :title="t('admin.layout.title')"
      :subtitle="t('admin.layout.subtitle')"
    />
    <router-view />
  </section>
</template>
