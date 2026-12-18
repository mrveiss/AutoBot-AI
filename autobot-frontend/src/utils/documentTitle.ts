// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { watch } from 'vue'
import i18n from '@/i18n'

let currentPageTitle = ''

function renderTitle(): void {
  if (!currentPageTitle) return
  document.title = `${currentPageTitle} - ${i18n.global.t('common.appName')}`
}

// The router's first navigation can run before initI18n() has loaded the locale messages, so the
// title is re-rendered whenever the translated product name changes. Watching the resolved name
// (not the active locale's messages) also covers the fallback locale loading after the active one (#23102).
watch(() => i18n.global.t('common.appName'), renderTitle)

/**
 * Set the browser tab title to "<page> - <product name>" (#19982).
 * The product name comes from the `common.appName` locale key, never a literal.
 */
export function setDocumentTitle(pageTitle: string): void {
  currentPageTitle = pageTitle
  renderTitle()
}
