// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { useI18n } from 'vue-i18n'

export type FigureText = (value: number | null | undefined, digits?: number, unit?: string) => string

/**
 * How the NPU pages write a figure: with its decimals and unit, or as "Not reported" when no worker
 * measured it (#24126). A measured 0 stays 0.
 */
export function useFigureText(): FigureText {
  const { t } = useI18n()
  return (value, digits = 0, unit = '') =>
    value === null || value === undefined
      ? t('fleet.notReported')
      : value.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits }) + unit
}
