<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  NavIconCluster — the icon-only controls on the header's right (#18240):
  Secrets, Preferences, the Minimal/Full toggle, Platform admin. The entries
  come from the nav registry (navIconItems); every icon carries an i18n
  aria-label and a kit tooltip. Platform admin is the SLM console: a new tab,
  shown only to admins (#20631). Advanced entries carry `.adv`
  so Minimal mode hides them (assets/css/components.css).
-->
<template>
  <div class="flex items-center gap-0.5" data-testid="nav-icon-cluster">
    <template v-for="item in leading" :key="item.labelKey">
      <NavIconLink :item="item" :badge="badgeFor(item)" />
    </template>
    <UiModeToggle ref="modeToggle" />
    <template v-for="item in trailing" :key="item.labelKey">
      <NavIconLink :item="item" />
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { navIconItems, type NavIconItem } from '@/config/navItems'
import { useApprovalGatesStore } from '@/stores/useApprovalGatesStore'
import { useUserStore } from '@/stores/useUserStore'
import UiModeToggle from '@/components/layout/UiModeToggle.vue'
import NavIconLink from '@/components/layout/NavIconLink.vue'

const userStore = useUserStore()
const approvals = useApprovalGatesStore()

// The list follows the session: loaded and live while signed in, cleared on logout (#20917).
watch(
  () => userStore.isAuthenticated,
  (signedIn) => (signedIn ? void approvals.start() : approvals.stop()),
  { immediate: true },
)

// A list cut at the read bound holds at least this many, shown as "N+" (#20487).
const badgeFor = (item: NavIconItem): number | string => {
  if (item.badgeSource !== 'approvals') return 0
  return approvals.truncated ? `${approvals.count}+` : approvals.count
}

const allowed = computed(() =>
  navIconItems.filter((item) => item.requires !== 'admin' || userStore.isAdmin),
)
const leading = computed(() => allowed.value.filter((item) => !item.afterToggle))
const trailing = computed(() => allowed.value.filter((item) => item.afterToggle))

const modeToggle = ref<InstanceType<typeof UiModeToggle> | null>(null)
defineExpose({ focusModeToggle: () => modeToggle.value?.focus() })
</script>
