// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Links into the sections of the Secrets page (#21909). `/secrets` is the one place secrets are managed; every other
 * surface links to the section it is about:
 *
 *   /secrets?vault=system             the system vault (administrators)
 *   /secrets?vault=general|chat       one scope of the credentials
 *   /secrets?type=<credential type>   one type of credential
 *   /secrets?view=duplicates          duplicated credentials (administrators)
 *   /secrets?view=<id>                a section another package adds (secretsSections.ts)
 *   /secrets/audit-log                the audit log (administrators)
 *   /secrets/llm-keys                 the virtual LLM keys (administrators)
 */
import type { LocationQuery, LocationQueryValue } from 'vue-router'

/** The name of the route all query links lead to. */
export const CREDENTIALS_ROUTE = 'secrets-manager'
const SECRETS_VAULTS = ['general', 'chat', 'system'] as const
export type SecretsVault = (typeof SECRETS_VAULTS)[number]

/** What the credentials section opens at. */
export interface SecretsDeepLink {
  vault?: SecretsVault
  type?: string
}

/** One query value as text; a repeated parameter counts as its first value. */
export function queryText(value: LocationQueryValue | LocationQueryValue[] | undefined): string {
  return (Array.isArray(value) ? value[0] : value) ?? ''
}

/** The credentials filter a query names. An unknown vault is dropped, so a mistyped link shows everything. */
export function secretsDeepLink(query: LocationQuery): SecretsDeepLink {
  const vault = SECRETS_VAULTS.find((v) => v === queryText(query.vault))
  return { vault, type: queryText(query.type) || undefined }
}
