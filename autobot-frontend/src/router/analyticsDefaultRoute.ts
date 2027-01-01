// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Where `/analytics` leads (#24383). Codebase analytics is an administrators' screen, so everybody else
 * lands on their usage. A `beforeEnter` and not a `redirect`: a redirect is resolved before the global
 * guard has read the session from storage, and would send an administrator to the wrong screen.
 * Split from router/index.ts, which is over the 600-line limit.
 */
import type { RouteRecordRaw } from 'vue-router'
import { useUserStore } from '@/stores/useUserStore'

export const analyticsDefaultRoute: RouteRecordRaw = {
  path: '',
  name: 'analytics-default',
  component: { render: () => null },
  beforeEnter: (to) => ({
    path: useUserStore().isAdmin ? '/analytics/codebase' : '/analytics/usage',
    query: to.query,
    hash: to.hash,
  }),
}
