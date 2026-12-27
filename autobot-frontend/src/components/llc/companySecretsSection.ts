// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The secrets of a company are a section of the Secrets page (#21909): `/secrets?view=company&company=<id>`.
 * Importing this file registers it; `router/llcRoutes.ts` does.
 */
import { defineAsyncComponent } from 'vue'
import { useLlcCompanyStore } from '@/stores/useLlcCompanyStore'
import { queryText } from '@/utils/secretsDeepLink'
import { addSecretsSection } from '@/utils/secretsSections'

const SECTION_ID = 'company'

addSecretsSection({
  id: SECTION_ID,
  labelKey: 'llc.secrets.sectionTitle',
  component: defineAsyncComponent(() => import('./CompanySecrets.vue')),
  props: (query) => ({ companyId: queryText(query.company) }),
  tabQuery: () => {
    const company = useLlcCompanyStore().selectedCompanyId
    return company ? { company } : null
  },
})

/** The secrets of one company. */
export function companySecretsLink(companyId: string): { path: string; query: Record<string, string> } {
  return { path: '/secrets', query: { view: SECTION_ID, company: companyId } }
}
