// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * @autobot/ui — builds the section-state labels from the app's translate function (#18681).
 * Keys live under `<keyPrefix>.state.{loading,unavailableTitle,unavailableBody,errorTitle}`.
 */

import type { LedgerStateLabels } from '../components/LedgerSectionState.vue'

export function buildLedgerStateLabels(
  translate: (key: string, params?: Record<string, string>) => string,
  keyPrefix: string,
): LedgerStateLabels {
  return {
    loading: translate(`${keyPrefix}.state.loading`),
    unavailableTitle: translate(`${keyPrefix}.state.unavailableTitle`),
    unavailableBody: (source: string) => translate(`${keyPrefix}.state.unavailableBody`, { source }),
    errorTitle: translate(`${keyPrefix}.state.errorTitle`),
  }
}
