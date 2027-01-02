<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  GH#9627: Contextual LLC sidebar — navigation spine for company-scoped views.

  Rendered by LlcCompanyLayout inside /llc/companies/:companyId/… routes.
  Every link but Secrets targets a :companyId-scoped child route so the layout —
  and this sidebar — stays mounted on navigation (#10750 B3). Dashboard / Goals /
  Org Chart resolve the active company from :companyId (via
  useLlcCompanyContext, which still falls back to ?company= for back-compat).
  Sprint & Kanban boards need a :boardId and are reached via the Backlog.
-->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { companySecretsLink } from '@/components/llc/companySecretsSection'
import { companySwitchTarget } from '@/router/llcCompanySwitch'
import { companyIdFromParams } from '@/router/llcGuards'
import { useLlcCompanyStore } from '@/stores/useLlcCompanyStore'
import { useApiClient } from '@/plugins/api'
import { useEventBus } from '@/composables/useEventBus'
import { createLogger } from '@/utils/debugUtils'
import { coalescedRead } from '@/utils/coalescedRead'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const companyStore = useLlcCompanyStore()
const api = useApiClient()
const live = useEventBus()
const logger = createLogger('LlcSidebar')

const companyId = computed(() => companyIdFromParams(route.params) || companyStore.selectedCompanyId)

// FR-GOV-03: pending board-approval count badge on the Approvals link.
const pendingApprovals = ref(0)

async function fetchPendingCount(): Promise<void> {
  const id = companyId.value
  if (!id) return
  try {
    // GET /api/llc/approvals returns the pending list for a company.
    const list = await api.get<unknown[]>(`/api/llc/approvals?company_id=${id}`)
    if (id !== companyId.value) return // a former company's answer is dropped (#24556)
    pendingApprovals.value = Array.isArray(list) ? list.length : 0
  } catch (err) {
    logger.error('Failed to load pending approval count', err)
  }
}

// Track + rebind the live subscription across company switches: the sidebar
// stays mounted (#10750 B3) and companyId is a computed, so re-subscribe on
// change (immediate covers mount). useEventBus also auto-cleans on unmount.
let unsubApprovals: (() => void) | null = null
const rereadPendingCount = coalescedRead(fetchPendingCount)
watch(
  companyId,
  (id) => {
    void fetchPendingCount()
    if (unsubApprovals) unsubApprovals()
    unsubApprovals = id
      ? live.subscribe(`company:${id}`, (ev) => {
          if (String(ev.event_type).includes('approval')) void fetchPendingCount()
        }, rereadPendingCount) // resync: read again (#24556)
      : null
  },
  { immediate: true },
)

interface SidebarLink {
  labelKey: string
  to: { path: string; query?: Record<string, string> }
}

const links = computed<SidebarLink[]>(() => {
  const id = companyId.value
  return [
    // The views are company-scoped (/llc/companies/:companyId/…) so the
    // LlcCompanyLayout — and therefore this sidebar — stays mounted (#10750 B3).
    { labelKey: 'nav.llcDashboard', to: { path: `/llc/companies/${id}/dashboard` } },
    { labelKey: 'nav.llcLedger', to: { path: `/llc/companies/${id}/ledger` } },
    { labelKey: 'nav.llcMailbox', to: { path: `/llc/companies/${id}/mailbox` } },
    { labelKey: 'nav.llcBacklog', to: { path: `/llc/companies/${id}/backlog` } },
    { labelKey: 'nav.llcBoards', to: { path: `/llc/companies/${id}/boards` } },
    { labelKey: 'nav.llcReviewInbox', to: { path: `/llc/companies/${id}/reviews` } },
    { labelKey: 'nav.llcPortfolios', to: { path: `/llc/companies/${id}/portfolios` } },
    { labelKey: 'nav.llcTimeline', to: { path: `/llc/companies/${id}/timeline` } },
    { labelKey: 'nav.llcGoals', to: { path: `/llc/companies/${id}/goals` } },
    { labelKey: 'nav.llcOrgChart', to: { path: `/llc/companies/${id}/org-chart` } },
    { labelKey: 'nav.llcMembers', to: { path: `/llc/companies/${id}/members` } },
    { labelKey: 'nav.llcTeams', to: { path: `/llc/companies/${id}/teams` } },
    { labelKey: 'nav.llcRoles', to: { path: `/llc/companies/${id}/roles` } },
    { labelKey: 'nav.llcHandbook', to: { path: `/llc/companies/${id}/handbook` } },
    { labelKey: 'nav.llcApprovals', to: { path: `/llc/companies/${id}/approvals` } },
    { labelKey: 'nav.llcCosts', to: { path: `/llc/companies/${id}/costs` } },
    { labelKey: 'nav.llcHeartbeat', to: { path: `/llc/companies/${id}/heartbeat` } },
    { labelKey: 'nav.llcRoutines', to: { path: `/llc/companies/${id}/routines` } },
    // #16901: the workflow builder had no entry at all and was reachable only by
    // typing the URL. Linked at `/automation/overview` rather than `/automation`,
    // which only redirects there — `isActive` compares the resolved path exactly,
    // so linking the redirect would leave the item never highlighted.
    // Reuses `nav.automation`, already translated in all 11 locales, rather than
    // adding a twelfth spelling of the same word.
    { labelKey: 'nav.automation', to: { path: `/llc/companies/${id}/automation/overview` } },
    { labelKey: 'nav.llcCeoChat', to: { path: `/llc/companies/${id}/ceo-chat` } },
    { labelKey: 'nav.llcActivity', to: { path: `/llc/companies/${id}/activity` } },
    { labelKey: 'nav.llcPortability', to: { path: `/llc/companies/${id}/portability` } },
    // #21909: the one link that leaves this layout; secrets are managed at /secrets only.
    { labelKey: 'nav.llcSecrets', to: companySecretsLink(id) },
    { labelKey: 'nav.llcSettings', to: { path: `/llc/companies/${id}/settings` } },
  ]
})

function isActive(link: SidebarLink): boolean {
  // All links are now plain company-scoped paths (#10750 B3); compare the
  // resolved route path only (query no longer participates in scoping).
  return route.path === link.to.path
}

/**
 * Switch the active company while staying on the equivalent view; ids of records the old company
 * owns (a board, a portfolio, a program) cannot follow, see companySwitchTarget (#21512).
 */
async function onCompanyChange(event: Event): Promise<void> {
  const id = (event.target as HTMLSelectElement).value
  if (!id || id === companyId.value) return
  companyStore.selectCompany(id)
  if (route.params.companyId) {
    await router.push(companySwitchTarget(route, id))
  }
}
</script>

<template>
  <aside class="llc-sidebar" :aria-label="t('nav.companyOs')">
    <div class="llc-sidebar-company">
      <label class="llc-sidebar-label" for="llc-company-select">
        {{ t('nav.companyOs') }}
      </label>
      <select
        id="llc-company-select"
        class="llc-sidebar-select"
        :value="companyId"
        @change="onCompanyChange"
      >
        <option v-if="!companyStore.hasCompanies" :value="companyId" disabled>
          {{ companyStore.selectedCompany?.name ?? companyId }}
        </option>
        <option v-for="company in companyStore.companies" :key="company.id" :value="company.id">
          {{ company.name }}
        </option>
      </select>
      <RouterLink class="llc-sidebar-switch" :to="{ name: 'llc-company-select' }">
        {{ t('nav.llcSelectCompany') }}
      </RouterLink>
    </div>

    <nav class="llc-sidebar-nav" :aria-label="t('nav.companyOs')">
      <RouterLink
        v-for="link in links"
        :key="link.labelKey"
        :to="link.to"
        class="llc-nav-item"
        :class="{ active: isActive(link) }"
        :aria-current="isActive(link) ? 'page' : undefined"
      >
        <span class="llc-nav-label">{{ t(link.labelKey) }}</span>
        <span
          v-if="link.labelKey === 'nav.llcApprovals' && pendingApprovals > 0"
          class="llc-nav-badge"
          :aria-label="t('nav.llcApprovalsPending', { count: pendingApprovals })"
        >
          {{ pendingApprovals }}
        </span>
      </RouterLink>
    </nav>
  </aside>
</template>

<style scoped>
/* Ember semantic tokens (src/assets/css/themes/ember.css):
   --bg-surface = sidebar bg · --color-accent = marigold accent (#C4651A light)
   --color-accent-subtle = active item bg · fallbacks keep non-ember themes legible */
.llc-sidebar {
  width: 13.5rem;
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 1rem;
  padding: 1rem 0.75rem;
  background: var(--bg-surface);
  border-right: 1px solid var(--border-default);
  min-height: 100%;
}

.llc-sidebar-company {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
}

.llc-sidebar-label {
  font-size: 0.6875rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--text-muted);
}

.llc-sidebar-select {
  width: 100%;
  padding: 0.375rem 0.5rem;
  font-size: var(--text-sm);
  border-radius: var(--radius-md, 8px);
  border: 1px solid var(--border-default);
  background: var(--bg-input);
  color: var(--text-primary);
}

.llc-sidebar-switch {
  font-size: var(--text-xs);
  color: var(--color-accent-text, var(--color-accent));
  text-decoration: none;
}

.llc-sidebar-switch:hover {
  text-decoration: underline;
}

.llc-sidebar-nav {
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
}

.llc-nav-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  padding: 0.4375rem 0.625rem;
  font-size: var(--text-sm);
  border-radius: var(--radius-md, 8px);
  border-left: 2px solid transparent;
  color: var(--text-secondary);
  text-decoration: none;
}

.llc-nav-badge {
  flex: none;
  min-width: 1.25rem;
  padding: 0 0.375rem;
  font-size: 0.6875rem;
  font-weight: 700;
  line-height: 1.25rem;
  text-align: center;
  border-radius: 999px;
  background: var(--color-accent);
  color: var(--color-on-accent);
}

.llc-nav-item:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.llc-nav-item.active {
  background: var(--color-accent-subtle);
  border-left-color: var(--color-accent);
  color: var(--color-accent-text, var(--color-accent));
  font-weight: 600;
}
</style>
