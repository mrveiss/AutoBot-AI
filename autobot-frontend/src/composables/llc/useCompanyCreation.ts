// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Submit step of the company creation wizard: create the company, import the chosen template into it
 * and open its workspace. A failure shows the backend's error-envelope message, never raw JSON (#22965).
 */
import { ref, type Ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { httpErrorText, isHttpError } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import { useCompanyTemplates, type CompanyTemplate } from '@/composables/llc/useCompanyTemplates'

/** Status the backend's request body-size guard answers with. */
const HTTP_PAYLOAD_TOO_LARGE = 413

const logger = createLogger('CompanyCreation')

export interface CompanyConfig {
  name: string
  issue_prefix: string
  mission: string
  monthly_budget_cents: number
  brand_color: string
}

/**
 * Derive a backend-valid company slug from the company name.
 * Backend requires slug matching ^[a-z0-9-]+$ (CompanyBase). We lowercase,
 * collapse runs of non-alphanumeric chars to a single dash, and strip
 * leading/trailing dashes. Falls back to a timestamp-based slug if empty.
 */
export function slugify(name: string): string {
  const slug = name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
  return slug || `company-${Date.now()}`
}

export function useCompanyCreation(
  config: Ref<CompanyConfig>,
  template: Ref<CompanyTemplate | null>,
  templateVariables: Ref<Record<string, string>>,
) {
  const router = useRouter()
  const api = useApiClient()
  const { t } = useI18n()
  const { importTemplate } = useCompanyTemplates()
  const loading = ref(false)
  const error = ref<string | null>(null)

  async function createCompany() {
    loading.value = true
    error.value = null
    try {
      // Field names must match the backend CompanyCreate/CompanyBase schema
      // (autobot-backend/llc/models/company.py): slug is required, the budget key is
      // budget_monthly_cents, the mission maps to description, and llc_status is left to the
      // backend default (ONBOARDING) - do not send a bogus status.
      const payload = {
        name: config.value.name,
        slug: slugify(config.value.name),
        issue_prefix: config.value.issue_prefix,
        description: config.value.mission || undefined,
        budget_monthly_cents: config.value.monthly_budget_cents,
        brand_color: config.value.brand_color,
      }
      logger.info('Creating company', payload)
      const created = await api.post<{ id: string }>('/api/llc/companies', payload)
      if (template.value) {
        logger.info('Importing template', { templateKey: template.value.key, companyId: created.id })
        // Built-in templates use their key as the template ID.
        await importTemplate(template.value.key, {
          target_company_id: created.id,
          variable_values: templateVariables.value,
        })
      }
      logger.info('Company created successfully', { companyId: created.id })
      // Open the new company's PM workspace (LlcCompanyLayout), not the sidebar-less
      // standalone /llc/dashboard; ?welcome=plan shows the planner card (#19938).
      await router.push({ path: `/llc/companies/${created.id}`, query: { welcome: 'plan' } })
    } catch (err) {
      logger.error('Failed to create company', err)
      // The body-size guard answers 413 with no `detail`; say what to change, not a generic failure.
      error.value = isHttpError(err) && err.status === HTTP_PAYLOAD_TOO_LARGE
        ? t('llc.wizard.tooLarge')
        : httpErrorText(err, t('llc.wizard.createFailed'))
    } finally {
      loading.value = false
    }
  }

  return { loading, error, createCompany }
}
