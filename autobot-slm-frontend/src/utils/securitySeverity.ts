// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

const DOT_CLASS: Record<string, string> = {
  low: 'bg-autobot-primary',
  medium: 'bg-autobot-dot-warn',
  high: 'bg-autobot-primary',
  critical: 'bg-autobot-dot-bad',
}

/** Whether the page has a word and a colour for *severity*; a name every object inherits is not one (#21933). */
export const isKnownSeverity = (severity: string): boolean => Object.prototype.hasOwnProperty.call(DOT_CLASS, severity)

/** The class of a severity's dot, neutral for a severity the page does not know. */
export const severityDot = (severity: string): string =>
  isKnownSeverity(severity) ? DOT_CLASS[severity] : 'bg-autobot-text-tertiary'
