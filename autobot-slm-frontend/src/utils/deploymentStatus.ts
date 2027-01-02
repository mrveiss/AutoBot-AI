// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** Badge classes and icon path of a deployment status, standard and blue-green (#726). */

export function deploymentStatusClass(status: string): string {
  switch (status) {
    case 'completed':
    case 'active':
      return 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg'
    case 'in_progress':
    case 'borrowing':
    case 'deploying':
    case 'verifying':
    case 'monitoring':
    case 'switching':
      return 'bg-autobot-pill-info-bg text-autobot-pill-info-fg'
    case 'pending':
    case 'rolling_back':
    case 'rolled_back':
      return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'
    case 'failed':
      return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
    default:
      return 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg'
  }
}

export function deploymentStatusIcon(status: string): string {
  switch (status) {
    case 'completed': return 'M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z'
    case 'in_progress': return 'M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z'
    case 'pending': return 'M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z'
    case 'failed': return 'M10 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2m7-2a9 9 0 11-18 0 9 9 0 0118 0z'
    case 'rolled_back': return 'M3 10h10a8 8 0 018 8v2M3 10l6 6m-6-6l6-6'
    default: return 'M8.228 9c.549-1.165 2.03-2 3.772-2 2.21 0 4 1.343 4 3 0 1.4-1.278 2.575-3.006 2.907-.542.104-.994.54-.994 1.093m0 3h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z'
  }
}
