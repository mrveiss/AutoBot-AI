// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The locale files, fetched on demand (#12342). Apart from i18n/index.ts so that a test
 * can decide when, and whether, a load finishes (#24230).
 */
export function importLocaleFile(locale: string): Promise<{ default: Record<string, unknown> }> {
  return import(`./locales/${locale}.json`)
}
