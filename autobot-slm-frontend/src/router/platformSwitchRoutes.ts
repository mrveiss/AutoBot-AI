// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Settings screens for installation-wide switches, moved from the main app's preferences (#17813). Children of
 * the `/settings` record in `./index.ts`.
 */

import type { RouteRecordRaw } from 'vue-router'

export const platformSwitchRoutes: RouteRecordRaw[] = [
  {
    path: 'admin/feature-flags', // access control enforcement
    name: 'settings-admin-feature-flags',
    component: () => import('@/views/settings/admin/FeatureFlagsSettings.vue'),
    meta: { title: 'Feature Flags', parent: 'settings', admin: true },
  },
  {
    path: 'admin/schedulers', // background job switches
    name: 'settings-admin-schedulers',
    component: () => import('@/views/settings/admin/SchedulerSettings.vue'),
    meta: { title: 'Schedulers', parent: 'settings', admin: true },
  },
  {
    path: 'admin/telegram', // the installation's Telegram bot
    name: 'settings-admin-telegram',
    component: () => import('@/views/settings/admin/TelegramSettings.vue'),
    meta: { title: 'Telegram', parent: 'settings', admin: true },
  },
]
