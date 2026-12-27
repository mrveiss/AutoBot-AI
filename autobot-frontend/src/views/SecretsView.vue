<template>
  <div class="secrets-view view-container">
    <div class="secrets-content">
      <!-- Security notice -->
      <div class="security-notice">
        <div class="notice-inner">
          <Icon name="shield-alt" class="notice-icon" />
          <div class="notice-content">
            <h3 class="notice-title">{{ $t('views.secrets.noticeTitle') }}</h3>
            <p class="notice-text">
              {{ $t('views.secrets.noticeText') }}
            </p>
          </div>
        </div>
      </div>

      <!-- Sub-navigation: switch between Secrets and LLM API Keys -->
      <nav class="secrets-tabs" :aria-label="$t('views.secrets.tabsLabel')">
        <router-link
          :to="{ name: 'secrets-manager' }"
          class="secrets-tab"
          :active-class="onSection ? '' : 'secrets-tab--active'"
          :exact-active-class="onSection ? '' : 'secrets-tab--active'"
          :aria-current-value="onSection ? 'false' : 'page'"
        >
          {{ $t('nav.secrets') }}
        </router-link>
        <router-link
          v-if="userStore.isAdmin"
          :to="{ name: 'secrets-llm-keys' }"
          class="secrets-tab"
          active-class="secrets-tab--active"
        >
          {{ $t('nav.llmApiKeys') }}
        </router-link>
        <!-- Issue #16429: audit log reads GET /api/audit/logs, which is
             admin-only (api/audit.py) -- same gate as the LLM API Keys tab. -->
        <router-link
          v-if="userStore.isAdmin"
          :to="{ name: 'secrets-audit-log' }"
          class="secrets-tab"
          active-class="secrets-tab--active"
        >
          {{ $t('secrets.auditLog.title') }}
        </router-link>
        <!-- #17850: duplicated stored credentials, a section of this page (/secrets?view=duplicates); its
             endpoints are admin-only like the tabs above. -->
        <router-link
          v-if="userStore.isAdmin"
          :to="{ name: 'secrets-manager', query: { view: DUPLICATES_VIEW } }"
          class="secrets-tab"
          :class="{ 'secrets-tab--active': onDuplicates }"
          active-class=""
          exact-active-class=""
          :aria-current-value="onDuplicates ? 'page' : 'false'"
        >
          {{ $t('admin.cleanup.secretDuplicates.title') }}
        </router-link>
        <!-- #21909: a section another package adds (utils/secretsSections.ts); the page knows none by name. -->
        <router-link
          v-for="tab in sectionTabs"
          :key="tab.id"
          :to="tab.to"
          class="secrets-tab"
          :class="{ 'secrets-tab--active': tab.open }"
          active-class=""
          exact-active-class=""
          :aria-current-value="tab.open ? 'page' : 'false'"
        >
          {{ $t(tab.labelKey) }}
        </router-link>
      </nav>

      <!-- Child views (secrets manager / LLM API keys) -->
      <DuplicateSecrets v-if="onDuplicates" />
      <component :is="openSection.component" v-else-if="openSection" :key="JSON.stringify(openProps)" v-bind="openProps" />
      <BaseAlert v-else-if="view" variant="warning" :message="$t('views.secrets.sectionUnavailable')" data-testid="section-unavailable">
        <template #actions>
          <router-link :to="{ name: CREDENTIALS_ROUTE }">{{ $t('views.secrets.showCredentials') }}</router-link>
        </template>
      </BaseAlert>
      <router-view v-else />
    </div>
  </div>
</template>

<script setup lang="ts">
// View-level component for secrets management layout
// Issue #753: Design token usage instead of Tailwind utilities
// Issue #10488: Sub-navigation hosts Secrets Manager + LLM API Keys
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { BaseAlert } from '@autobot/ui'
import DuplicateSecrets from '@/components/secrets/DuplicateSecrets.vue'
import Icon from '@/components/ui/Icon.vue'
import { useUserStore } from '@/stores/useUserStore'
import { CREDENTIALS_ROUTE, queryText } from '@/utils/secretsDeepLink'
import { DUPLICATES_VIEW, secretsSections } from '@/utils/secretsSections'

// LLM API keys are admin-managed (the /secrets/llm-keys route + backend are
// admin-gated) — only show that tab to admins so non-admins don't see a tab
// that redirects. (#10488)
const userStore = useUserStore()

// #17850, #21909: `?view=` shows a section in place of the manager: the duplicated credentials (admin only), or one
// another package added. They are query links into the manager's own route, so the manager's tab is active only when
// none is open. A view this page does not have says so instead of showing the manager as if it were the section.
const route = useRoute()
const sections = secretsSections()
const view = computed(() => (route.name === CREDENTIALS_ROUTE ? queryText(route.query.view) : ''))
const onDuplicates = computed(() => userStore.isAdmin && view.value === DUPLICATES_VIEW)
const openSection = computed(() => sections.find((section) => section.id === view.value))
const openProps = computed(() => openSection.value?.props(route.query) ?? {})
const onSection = computed(() => Boolean(view.value))

/** A section has a tab while it is open, or while it has something to offer. */
const sectionTabs = computed(() =>
  sections.flatMap(({ id, labelKey, tabQuery }) => {
    const open = id === view.value
    const query = open ? route.query : tabQuery()
    return query ? [{ id, labelKey, open, to: { name: CREDENTIALS_ROUTE, query: { ...query, view: id } } }] : []
  }),
)
</script>

<style scoped>
/* ============================================
 * SECRETS VIEW - Using Design Tokens
 * ============================================ */

.secrets-content {
  width: 100%;
  padding: var(--spacing-md) var(--spacing-md) var(--spacing-xl);
}

/* ============================================
 * SECURITY NOTICE
 * ============================================ */

.security-notice {
  margin-bottom: var(--spacing-xl);
  background: var(--color-warning-bg);
  border: 1px solid var(--color-warning-border);
  border-radius: var(--radius-md);
  padding: var(--spacing-md);
}

.notice-inner {
  display: flex;
  align-items: flex-start;
  gap: var(--spacing-md);
}

.notice-icon {
  font-size: var(--text-lg);
  color: var(--color-warning);
  flex-shrink: 0;
  margin-top: var(--spacing-0-5);
}

.notice-content {
  flex: 1;
}

.notice-title {
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--color-warning);
  margin: 0 0 var(--spacing-xs) 0;
}

.notice-text {
  font-size: var(--text-sm);
  color: var(--color-warning);
  margin: var(--spacing-0);
}

/* ============================================
 * SUB-NAVIGATION TABS
 * ============================================ */

.secrets-tabs {
  display: flex;
  gap: var(--spacing-2);
  margin-bottom: var(--spacing-xl);
  border-bottom: 1px solid var(--border-default);
}

.secrets-tab {
  padding: var(--spacing-2) var(--spacing-4);
  font-size: var(--text-sm);
  font-weight: 500;
  color: var(--text-secondary);
  text-decoration: none;
  border-bottom: 2px solid transparent;
  margin-bottom: -1px;
  transition: color var(--duration-150) ease, border-color var(--duration-150) ease;
}

.secrets-tab:hover {
  color: var(--text-primary);
  background: var(--bg-hover);
}

.secrets-tab--active {
  color: var(--color-primary);
  border-bottom-color: var(--color-primary);
}
</style>
