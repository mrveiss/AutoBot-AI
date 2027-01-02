// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Which sections of Codebase Analytics are reading their stored result again (#24631). */
import { reactive } from 'vue'

export function useSectionRefresh() {
  const refreshing = reactive<Record<string, boolean>>({})
  const reread = async (section: string, load: () => Promise<unknown>): Promise<void> => {
    refreshing[section] = true
    try {
      await load()
    } finally {
      refreshing[section] = false
    }
  }
  return { refreshing, reread }
}
