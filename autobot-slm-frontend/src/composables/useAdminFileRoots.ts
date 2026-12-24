// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { createAutobotBackendClient } from '@/composables/useAutobotApi'

/** The directories the admin file browser may open, as served by the API; the first is where it starts (#22149). */
export function useAdminFileRoots() {
  const client = createAutobotBackendClient()

  async function listFileRoots(): Promise<string[]> {
    const response = await client.get<{ roots: string[] }>('/files/roots')
    return response.roots
  }

  return { listFileRoots }
}
