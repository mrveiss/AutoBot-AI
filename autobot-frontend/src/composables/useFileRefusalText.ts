// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Why a drop zone for one file did not take a file, in words (#22365). The screen says what it takes; that a second
// file was left out reads the same everywhere. A zone with a size limit needs a sentence of its own for that.
import { useI18n } from 'vue-i18n'
import type { FileRefusal } from '@autobot/ui'

export function useFileRefusalText(wrongType: () => string) {
  const { t } = useI18n()
  return ({ file, reason }: FileRefusal): string =>
    reason === 'count' ? t('ui.fileDrop.oneOnly', { name: file.name }) : wrongType()
}
