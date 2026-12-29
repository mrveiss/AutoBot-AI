// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Where a page sends a person to decide a proposal it just filed (#21383).
 *
 * The inbox shows removal proposals and the person's other waiting approvals with or without a company, so
 * with none selected it is the company-less `/approvals`, not the company picker, which shows none of them.
 */
import { computed } from 'vue'
import { useLlcCompanyStore } from '@/stores/useLlcCompanyStore'

export function useApprovalsLink() {
  const llcStore = useLlcCompanyStore()
  return computed(() =>
    llcStore.selectedCompanyId
      ? { name: 'llc-approvals', params: { companyId: llcStore.selectedCompanyId } }
      : { name: 'approvals' },
  )
}
