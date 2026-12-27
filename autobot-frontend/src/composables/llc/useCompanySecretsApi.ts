// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The secrets of one company (GH#11388). Values are write-only: they are sent once and never read back.
 *
 * Every call names its company (`orgScope`). The API client adds the selected company by itself only on `/llc` pages,
 * and these secrets are managed at `/secrets` (#21909). The backend would fall back to the company in the path; naming
 * it keeps the header and the path the same company, also when another one is selected.
 */
import { useApiClient } from '@/plugins/api'
import type { components } from '@/types/generated/api'
import { orgScope } from '@/utils/orgContext'

export type CompanySecretSummary = components['schemas']['SecretSummary']

export function useCompanySecretsApi(companyId: () => string) {
  const api = useApiClient()
  const id = () => encodeURIComponent(companyId())

  /** Names and versions; the backend never lists a value. */
  function listCompanySecrets(): Promise<CompanySecretSummary[]> {
    return api.get<CompanySecretSummary[]>(`/api/llc/secrets/${id()}`, orgScope(companyId()))
  }

  /** Create a secret, or give an existing one its next version. */
  function saveCompanySecret(name: string, value: string): Promise<unknown> {
    return api.post(`/api/llc/secrets/${id()}`, { name, value }, orgScope(companyId()))
  }

  function revokeCompanySecret(name: string): Promise<unknown> {
    return api.delete(`/api/llc/secrets/${id()}/${encodeURIComponent(name)}`, orgScope(companyId()))
  }

  return { listCompanySecrets, saveCompanySecret, revokeCompanySecret }
}
