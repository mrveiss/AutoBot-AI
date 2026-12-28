// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The Monitoring section's child routes, split from `router/index.ts` so that
 * file stays under the frontend size guard (#17885) as sections grow (#18391).
 * `meta.admin` routes are refused to non-admins by the guard in `index.ts`, and
 * MonitoringView does not offer their tabs.
 */

import type { RouteRecordRaw } from 'vue-router'

export const monitoringChildren: RouteRecordRaw[] = [
  {
    path: '',
    name: 'monitoring-default',
    redirect: '/monitoring/system',
    meta: { admin: true },
  },
  {
    path: 'system',
    name: 'monitoring-system',
    component: () => import('@/views/monitoring/SystemMonitor.vue'),
    meta: { title: 'System Monitor', parent: 'monitoring', admin: true }
  },
  {
    path: 'logs',
    name: 'monitoring-logs',
    component: () => import('@/views/monitoring/LogViewer.vue'),
    meta: { title: 'Log Viewer', parent: 'monitoring', admin: true }
  },
  {
    path: 'dashboards',
    name: 'monitoring-dashboards',
    component: () => import('@/views/monitoring/GrafanaDashboards.vue'),
    meta: { title: 'Grafana Dashboards', parent: 'monitoring', admin: true }
  },
  {
    path: 'alerts',
    name: 'monitoring-alerts',
    component: () => import('@/views/monitoring/AlertsMonitor.vue'),
    meta: { title: 'Alerts', parent: 'monitoring', admin: true }
  },
  {
    path: 'errors',
    name: 'monitoring-errors',
    component: () => import('@/views/monitoring/ErrorMonitor.vue'),
    meta: { title: 'Error Monitoring', parent: 'monitoring', admin: true }
  },
  // Admin monitoring (migrated from main AutoBot frontend - Issue #729)
  {
    path: 'admin',
    name: 'monitoring-admin',
    component: () => import('@/views/monitoring/admin/AdminMonitoringView.vue'),
    meta: { title: 'Admin Dashboard', parent: 'monitoring', admin: true }
  },
  // #18391 AC2: every company's agent ledger, admin only (the API requires ADMIN_SYSTEM)
  {
    path: 'agent-ledger',
    name: 'monitoring-agent-ledger',
    component: () => import('@/views/monitoring/AgentLedgerMonitor.vue'),
    meta: { title: 'Agent Ledger', parent: 'monitoring', admin: true }
  },
  // #18278: the main backend's validation report, admin only like its /generate action
  {
    path: 'validation',
    name: 'monitoring-validation',
    component: () => import('@/views/monitoring/ValidationDashboard.vue'),
    meta: { title: 'Validation', parent: 'monitoring', admin: true }
  },
  // #18277: what browsers reported to the main backend; /rum/export and every write are admin only
  {
    path: 'rum',
    name: 'monitoring-rum',
    component: () => import('@/views/monitoring/RumMonitor.vue'),
    meta: { title: 'Real User Monitoring', parent: 'monitoring', admin: true }
  },
  // #19484: this install's own metrics, read from the main backend; admin only like the screens above
  {
    path: 'install',
    name: 'monitoring-install',
    component: () => import('@/views/monitoring/InstallMetrics.vue'),
    meta: { title: 'Install metrics', parent: 'monitoring', admin: true }
  },
  // #12632: which facts each node's memory uses, and what the next prune would delete
  {
    path: 'memory',
    name: 'monitoring-memory',
    component: () => import('@/views/monitoring/MemoryLifecycle.vue'),
    meta: { title: 'Memory', parent: 'monitoring', admin: true }
  },
  // Issue #752: Performance — moved from standalone /performance into monitoring
  // #19851: the performance sections are children of PerformanceView, which owns the
  // route's one performance poll; the overview reads it instead of polling again.
  {
    path: 'performance',
    component: () => import('@/views/PerformanceView.vue'),
    meta: { title: 'Performance', parent: 'monitoring', admin: true },
    children: [
      {
        path: '',
        name: 'monitoring-performance',
        redirect: '/monitoring/performance/overview',
        meta: { title: 'Performance', admin: true }
      },
      {
        path: 'overview',
        name: 'monitoring-performance-overview',
        component: () => import('@/views/performance/PerformanceOverview.vue'),
        meta: { title: 'Performance Overview', parent: 'monitoring', admin: true }
      },
      {
        path: 'traces',
        name: 'monitoring-performance-traces',
        component: () => import('@/views/performance/TracingView.vue'),
        meta: { title: 'Distributed Traces', parent: 'monitoring', admin: true }
      },
      {
        path: 'slos',
        name: 'monitoring-performance-slos',
        component: () => import('@/views/performance/SLODashboard.vue'),
        meta: { title: 'SLO Dashboard', parent: 'monitoring', admin: true }
      },
      {
        path: 'alerts',
        name: 'monitoring-performance-alerts',
        component: () => import('@/views/performance/AlertRulesView.vue'),
        meta: { title: 'Alert Rules', parent: 'monitoring', admin: true }
      },
    ]
  },
]
